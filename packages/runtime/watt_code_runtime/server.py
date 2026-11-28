"""The runtime process: a Unix socket control plane plus the main-thread cell runner.

The host and the runtime speak UTF-8 JSON Lines over ``--socket``. A control
thread accepts connections, answers ``status`` and ``interrupt`` while the main
thread runs the model's code, and queues ``execute`` work; running on the main
thread is what makes the SIGINT handler land inside that code and only while it
runs. ``stop`` replies first and then exits 0; the host owns the process group.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import pathlib
import queue
import re
import signal
import socket
import stat
import sys
import threading
import traceback

# `-I` (isolated) implies -P, so the script directory is not on sys.path.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import service_client
import spawn_guard
from background_calls import bind_svc_bg, kill_call
from cell import Cell
from commands_log import CommandsLog
from files import bind_files, bind_image_to_llm
from jobs import Job, bind_sh_bg, kill_job, running
from journal import Journal, JournalError
from output import SHOW_LIMIT_CHOICES
from shell import bind_sh, kill_active_groups

SOCKET_ROOT = "/opt/wc"
OWNER_COMMAND = 'sudo mkdir -m 700 /opt/wc && sudo chown "$USER" /opt/wc'
# macOS `sun_path` holds 104 bytes including the terminating NUL byte.
MAX_SOCKET_PATH_BYTES = 103
RUNTIME_ID = re.compile(
    r"rt1_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
)
# v2 adds background jobs: status jobs/ended, kill_job, ack_job_notices, job_ended events.
# v3 adds the service_stale event.
# v4 adds background calls: a job summary has a kind, a job may end with cause "timeout".
PROTOCOL_VERSION = 7
# Same literal as the host's SWAPPED_OUT_FILE.
SWAPPED_OUT_FILE = "swapped-out.txt"
JOB_ID = re.compile(
    r"jb1_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
)
ENVELOPE_FIELDS = frozenset({"v", "requestId", "runtimeId"})
REQUEST_FIELDS = {
    "hello": frozenset(),
    "status": frozenset(),
    "execute": frozenset({"executionId", "code", "showMaxBytes", "sessionId", "services"}),
    "interrupt": frozenset({"executionId"}),
    "stop": frozenset(),
    "kill_job": frozenset({"jobId"}),
    "ack_job_notices": frozenset({"jobIds"}),
}


class SocketPathError(Exception):
    """The fixed socket location is unusable; the runtime never falls back."""


def validate_socket_path(
    socket_path: str,
    runtime_id: str,
    *,
    root: str = SOCKET_ROOT,
    expected_uid: int | None = None,
) -> None:
    """Check the owner-created socket root and the derived socket path.

    ``root`` and ``expected_uid`` exist for negative unit tests; production
    calls pass neither, so `/opt/wc` is a fixed location rather than a
    configuration surface. Nothing is created, repaired or removed here: an
    existing path belongs to the host registry, which alone may clean a
    leftover it recorded for this runtime.
    """
    uid = os.getuid() if expected_uid is None else expected_uid
    expected = os.path.join(root, f"{runtime_id}.sock")
    if socket_path != expected:
        raise SocketPathError(
            f"--socket {socket_path!r} is not the registered location {expected!r}"
        )
    if len(socket_path.encode("utf-8")) > MAX_SOCKET_PATH_BYTES:
        raise SocketPathError(
            f"socket path {socket_path!r} is longer than {MAX_SOCKET_PATH_BYTES} bytes"
        )

    try:
        root_info = os.lstat(root)
    except FileNotFoundError:
        raise SocketPathError(
            f"socket directory {root} does not exist; create it with: {OWNER_COMMAND}"
        ) from None
    except OSError as error:
        raise SocketPathError(
            f"cannot inspect socket directory {root}: {error}"
        ) from error
    if stat.S_ISLNK(root_info.st_mode):
        raise SocketPathError(
            f"socket directory {root} is a symlink; it must be a real directory owned by "
            f"uid {uid} with mode 0700: {OWNER_COMMAND}"
        )
    if not stat.S_ISDIR(root_info.st_mode):
        raise SocketPathError(
            f"socket directory {root} is not a directory: {OWNER_COMMAND}"
        )
    if root_info.st_uid != uid:
        raise SocketPathError(
            f"socket directory {root} is owned by uid {root_info.st_uid}, expected {uid}: "
            f"{OWNER_COMMAND}"
        )
    root_mode = stat.S_IMODE(root_info.st_mode)
    if root_mode != 0o700:
        raise SocketPathError(
            f"socket directory {root} has mode {root_mode:04o}, expected 0700: {OWNER_COMMAND}"
        )

    resolved = os.path.realpath(root)
    try:
        resolved_info = os.lstat(resolved)
    except OSError as error:
        raise SocketPathError(
            f"cannot inspect resolved socket directory {resolved}: {error}"
        ) from error
    if (
        not stat.S_ISDIR(resolved_info.st_mode)
        or resolved_info.st_uid != uid
        or stat.S_IMODE(resolved_info.st_mode) != 0o700
    ):
        raise SocketPathError(
            f"socket directory {root} resolves to {resolved}, which is not a directory owned "
            f"by uid {uid} with mode 0700: {OWNER_COMMAND}"
        )
    if (
        len(os.path.join(resolved, f"{runtime_id}.sock").encode("utf-8"))
        > MAX_SOCKET_PATH_BYTES
    ):
        raise SocketPathError(f"resolved socket path for {runtime_id} is too long")

    try:
        existing = os.lstat(socket_path)
    except FileNotFoundError:
        return
    except OSError as error:
        raise SocketPathError(
            f"cannot inspect socket path {socket_path}: {error}"
        ) from error
    if stat.S_ISLNK(existing.st_mode):
        reason = "is a symlink"
    elif not stat.S_ISSOCK(existing.st_mode):
        reason = "is not a Unix socket"
    else:
        reason = "already exists (a leftover socket is cleaned by the host registry, not by the runtime)"
    raise SocketPathError(
        f"socket path {socket_path} {reason}; the runtime never removes or replaces it"
    )


def _job_summary(job) -> dict:
    if not isinstance(job, Job):  # a background call's record
        return {
            "id": job.id,
            "kind": "call",
            "args": job.name,
            "purpose": job.purpose,
            "startedAt": job.started_at,
            "cancelling": job.cancelling,
        }
    return {
        "id": job.id,
        "kind": "command",
        "args": job.args,
        "purpose": job.purpose,
        "startedAt": job.started_at,
        "stdoutPath": job.stdout_path,
        "stderrPath": job.stderr_path,
    }


class FrameError(Exception):
    """A request frame the protocol refuses."""

    def __init__(self, code: str, message: str, request_id: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.request_id = request_id


def _response(request_id: str | None, runtime_id: str, body: dict) -> bytes:
    frame = {"v": PROTOCOL_VERSION, "requestId": request_id, "runtimeId": runtime_id}
    frame.update(body)
    return (json.dumps(frame, ensure_ascii=False) + "\n").encode("utf-8")


def _error(request_id: str, runtime_id: str, code: str, message: str) -> bytes:
    return _response(
        request_id, runtime_id, {"type": "error", "code": code, "message": message}
    )


def parse_frame(raw: bytes, runtime_id: str) -> dict:
    """Validate one request frame; unknown version, type, field or value is refused."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise FrameError("BAD_FRAME", "frame is not valid UTF-8") from None
    try:
        frame = json.loads(text)
    except json.JSONDecodeError:
        raise FrameError("BAD_FRAME", "frame is not JSON") from None
    if not isinstance(frame, dict):
        raise FrameError("BAD_FRAME", "frame must be a JSON object")

    version = frame.get("v")
    if isinstance(version, bool) or not isinstance(version, int):
        raise FrameError("BAD_FRAME", "missing or non-integer v")
    raw_request_id = frame.get("requestId")
    request_id = raw_request_id if isinstance(raw_request_id, str) else ""
    if version != PROTOCOL_VERSION:
        raise FrameError(
            "VERSION_UNSUPPORTED", f"unsupported frame version {version}", request_id
        )
    if not request_id:
        raise FrameError("BAD_FRAME", "missing or empty requestId")
    frame_runtime = frame.get("runtimeId")
    if not isinstance(frame_runtime, str) or not frame_runtime:
        raise FrameError("BAD_FRAME", "missing or empty runtimeId", request_id)
    if frame_runtime != runtime_id:
        raise FrameError(
            "IDENTITY_MISMATCH",
            f"runtimeId {frame_runtime!r} is not {runtime_id!r}",
            request_id,
        )

    kind = frame.get("type")
    if not isinstance(kind, str) or kind not in REQUEST_FIELDS:
        raise FrameError("BAD_FRAME", f"unknown frame type {kind!r}", request_id)
    allowed = ENVELOPE_FIELDS | {"type"} | REQUEST_FIELDS[kind]
    unknown = sorted(set(frame) - allowed)
    if unknown:
        raise FrameError("BAD_FRAME", f"unknown frame field {unknown[0]!r}", request_id)
    missing = sorted(allowed - set(frame))
    if missing:
        raise FrameError("BAD_FRAME", f"missing frame field {missing[0]!r}", request_id)

    if kind in ("execute", "interrupt"):
        if not isinstance(frame["executionId"], str) or not frame["executionId"]:
            raise FrameError(
                "BAD_FRAME", "executionId must be a non-empty string", request_id
            )
    if kind == "execute" and not isinstance(frame["code"], str):
        raise FrameError("BAD_FRAME", "code must be a string", request_id)
    if kind == "execute" and not (
        isinstance(frame["sessionId"], str) and frame["sessionId"]
    ):
        raise FrameError(
            "BAD_FRAME", "sessionId must be a non-empty string", request_id
        )
    if kind == "execute" and not (
        type(frame["showMaxBytes"]) is int
        and frame["showMaxBytes"] in SHOW_LIMIT_CHOICES
    ):
        raise FrameError(
            "BAD_FRAME",
            "showMaxBytes must be one of the output limit choices",
            request_id,
        )
    if kind == "execute" and not (
        isinstance(frame["services"], list)
        and all(isinstance(name, str) for name in frame["services"])
    ):
        raise FrameError("BAD_FRAME", "services must be a list of strings", request_id)
    if kind == "kill_job" and not (
        isinstance(frame["jobId"], str) and JOB_ID.fullmatch(frame["jobId"])
    ):
        raise FrameError("BAD_FRAME", "jobId must be a job id", request_id)
    if kind == "ack_job_notices" and not (
        isinstance(frame["jobIds"], list)
        and all(
            isinstance(item, str) and JOB_ID.fullmatch(item) for item in frame["jobIds"]
        )
    ):
        raise FrameError("BAD_FRAME", "jobIds must be a list of job ids", request_id)
    return frame


class Connection:
    """One accepted control connection; responses are written under its lock."""

    def __init__(self, client: socket.socket) -> None:
        self.socket = client
        self.lock = threading.Lock()
        self.request_ids: set[str] = set()

    def send(self, payload: bytes) -> None:
        with self.lock:
            try:
                self.socket.sendall(payload)
            except OSError:
                pass  # the peer is gone; this connection's read loop will end


class Server:
    """The listening socket, the control threads and the main-thread executor."""

    def __init__(
        self, runtime_id: str, socket_path: str, journal: Journal, services: str
    ) -> None:
        self.runtime_id = runtime_id
        self.socket_path = socket_path
        self.journal = journal
        self.cell = Cell(runtime_id, journal, self._set_executing)
        # Nesting depth of defer_interrupts() and whether a SIGINT arrived inside it.
        self._defer_depth = 0
        self._deferred_interrupt = False
        # Background jobs that ended and whose notice the host has not acknowledged.
        self._ended_jobs: list[dict] = []
        self._ended_lock = threading.Lock()
        # Handshaken connections: job_ended events go to all of them.
        self._connections: set[Connection] = set()
        self._connections_lock = threading.Lock()
        runtime_dir = os.path.dirname(journal.current_path)
        self.commands_log = CommandsLog(runtime_dir)
        # The host writes this file (swapped-out context); the model reads it by this name.
        self.cell.namespace["SWAPPED_OUT"] = pathlib.Path(runtime_dir, SWAPPED_OUT_FILE)
        # Set by the first execute (service-relay R7); this copy, not the name, is what later executes compare with.
        self._session_id: str | None = None
        # The session root is the runtime's start directory, fixed for its lifetime.
        session_root = os.getcwd()
        current = lambda: self.cell.execution_id  # noqa: E731
        self.cell.namespace["sh"] = bind_sh(
            session_root,
            self.defer_interrupts,
            commands_log=self.commands_log,
            current_execution=current,
        )
        self.cell.namespace["sh_bg"], self.cell.namespace["jobs"] = bind_sh_bg(
            session_root,
            self.defer_interrupts,
            self.commands_log,
            runtime_dir,
            self._job_ended,
            current,
        )
        self.cell.namespace["svc_bg"] = bind_svc_bg(
            self.defer_interrupts,
            self.commands_log,
            runtime_dir,
            self._job_ended,
            current,
        )
        (
            self.cell.namespace["read_file"],
            self.cell.namespace["write_file"],
            self.cell.namespace["edit_file"],
        ) = bind_files(session_root, self.defer_interrupts)
        self.cell.namespace["image_to_llm"] = bind_image_to_llm(
            session_root, self.cell.deliver_image
        )
        self.cell.namespace["svc"] = service_client.bind_svc(
            services, self._service_stale
        )
        for problem in service_client.skipped:
            journal.write("lifecycle", f"service not bound: {problem}\n", None)
        self.jobs: queue.Queue[tuple[Connection, dict]] = queue.Queue()
        self.state_lock = threading.Lock()
        self.active_execution_id: str | None = None
        self._interrupt_requested: str | None = None
        self.listener: socket.socket | None = None
        self._executing = False

    def serve(self) -> int:
        # sh and sh_bg are bound; from now on cell code may not spawn directly.
        spawn_guard.install()
        signal.signal(signal.SIGINT, self._on_sigint)
        signal.signal(signal.SIGTERM, self._on_sigterm)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(self.socket_path)
            os.chmod(self.socket_path, 0o600)
            listener.listen(8)
        except OSError as error:
            listener.close()
            print(
                f"watt-code runtime: cannot listen on {self.socket_path}: {error}",
                file=sys.stderr,
            )
            return 1
        self.listener = listener
        self._log("lifecycle", f"runtime {self.runtime_id} listening", None)
        threading.Thread(
            target=self._accept_loop, name="watt-control", daemon=True
        ).start()
        self._execute_loop()
        return 0

    def _set_executing(self, value: bool) -> None:
        self._executing = value
        if value:
            with self.state_lock:
                pending = (
                    self._interrupt_requested is not None
                    and self._interrupt_requested == self.active_execution_id
                )
            if pending:
                # An interrupt that arrived during compile must not be lost.
                raise KeyboardInterrupt

    def _log(self, kind: str, text: str, execution_id: str | None) -> None:
        try:
            self.journal.write(kind, text, execution_id)
        except JournalError:
            pass  # the journal already reported the failure on the runtime's stderr

    def _on_sigint(self, signum: int, frame) -> None:
        # Only model code may be interrupted: everywhere else the signal is
        # swallowed so a finishing execution is never torn down mid-serialization.
        if not self._executing:
            return
        if self._defer_depth > 0:
            self._deferred_interrupt = True
            return
        raise KeyboardInterrupt

    def _unacknowledged(self) -> list[dict]:
        with self._ended_lock:
            return [dict(item) for item in self._ended_jobs]

    def _job_ended(self, job_id: str, cause: str) -> None:
        """Called when a background job ends: keep the end until the host acknowledges it."""
        with self._ended_lock:
            self._ended_jobs.append({"jobId": job_id, "cause": cause})
        # A lost event is fine: status.ended still has it.
        self._broadcast({"type": "job_ended", "jobId": job_id, "cause": cause})

    def _service_stale(self, service: str) -> None:
        """A failed call found the service's contract changed. A lost event is fine."""
        self._broadcast({"type": "service_stale", "service": service})

    def _broadcast(self, body: dict) -> None:
        event = _response(None, self.runtime_id, body)
        with self._connections_lock:
            connections = list(self._connections)
        for connection in connections:
            connection.send(event)

    def _on_sigterm(self, signum: int, frame) -> None:
        # An explicit stop (panel, switch, stop.py) sends SIGTERM first: sh
        # commands run in their own groups, so end them before exiting.
        kill_active_groups()
        self._shutdown()

    @contextlib.contextmanager
    def defer_interrupts(self):
        """Hold SIGINT inside the block; leaving the outermost block delivers it."""
        if threading.current_thread() is not threading.main_thread():
            # SIGINT interrupts the cell, which runs on the main thread. A
            # background call must neither hold it back nor receive it.
            yield
            return
        self._defer_depth += 1
        try:
            yield
        finally:
            self._defer_depth -= 1
        if self._defer_depth == 0 and self._deferred_interrupt:
            self._deferred_interrupt = False
            if self._executing:
                raise KeyboardInterrupt

    def _accept_loop(self) -> None:
        while True:
            listener = self.listener
            if listener is None:
                return
            try:
                client, _address = listener.accept()
            except OSError:
                return
            connection = Connection(client)
            threading.Thread(
                target=self._connection_loop,
                args=(connection,),
                name="watt-session",
                daemon=True,
            ).start()

    def _connection_loop(self, connection: Connection) -> None:
        handshaken = False
        try:
            reader = connection.socket.makefile("rb")
            while True:
                raw = reader.readline()
                if not raw:
                    return
                if not raw.endswith(b"\n"):
                    self._reject(
                        connection,
                        "",
                        "BAD_FRAME",
                        "frame is not newline-terminated",
                    )
                    return
                try:
                    frame = parse_frame(raw, self.runtime_id)
                except FrameError as error:
                    self._reject(
                        connection, error.request_id, error.code, error.message
                    )
                    if error.code == "IDENTITY_MISMATCH" or not handshaken:
                        return
                    continue
                request_id = frame["requestId"]
                if request_id in connection.request_ids:
                    self._reject(
                        connection, request_id, "BAD_FRAME", "duplicate requestId"
                    )
                    return
                connection.request_ids.add(request_id)
                if not handshaken:
                    if frame["type"] != "hello":
                        self._reject(
                            connection,
                            request_id,
                            "BAD_FRAME",
                            "the first frame must be hello",
                        )
                        return
                    handshaken = True
                    connection.send(
                        _response(request_id, self.runtime_id, {"type": "ok"})
                    )
                    with self._connections_lock:
                        self._connections.add(connection)
                    continue
                if frame["type"] == "hello":
                    self._reject(
                        connection,
                        request_id,
                        "BAD_FRAME",
                        "hello on an established connection",
                    )
                    return
                self._dispatch(connection, frame)
        finally:
            with self._connections_lock:
                self._connections.discard(connection)
            try:
                connection.socket.close()
            except OSError:
                pass

    def _reject(
        self, connection: Connection, request_id: str, code: str, message: str
    ) -> None:
        self._log("lifecycle", f"rejected frame: {code}: {message}", None)
        connection.send(_error(request_id, self.runtime_id, code, message))

    def _dispatch(self, connection: Connection, frame: dict) -> None:
        kind = frame["type"]
        request_id = frame["requestId"]
        if kind == "status":
            with self.state_lock:
                active = self.active_execution_id
            connection.send(
                _response(
                    request_id,
                    self.runtime_id,
                    {
                        "type": "status",
                        "state": "busy" if active is not None else "idle",
                        "executionId": active,
                        "processGroupId": os.getpgrp(),
                        "jobs": [_job_summary(job) for job in running()],
                        "ended": self._unacknowledged(),
                    },
                )
            )
            return
        if kind == "execute":
            execution_id = frame["executionId"]
            with self.state_lock:
                busy = self.active_execution_id is not None
                if not busy:
                    self.active_execution_id = execution_id
            if busy:
                connection.send(
                    _error(
                        request_id,
                        self.runtime_id,
                        "BUSY",
                        "the runtime is still running another execution",
                    )
                )
                return
            self.jobs.put((connection, frame))
            return
        if kind == "interrupt":
            execution_id = frame["executionId"]
            with self.state_lock:
                active = self.active_execution_id
                if active == execution_id:
                    # An accepted execution may not have reached the main thread
                    # yet; the request is kept so that gap cannot swallow it.
                    self._interrupt_requested = execution_id
            if active != execution_id:
                connection.send(
                    _error(
                        request_id,
                        self.runtime_id,
                        "NOT_ACTIVE",
                        f"{execution_id} is not the active execution",
                    )
                )
                return
            try:
                os.killpg(os.getpgrp(), signal.SIGINT)
            except OSError as error:
                connection.send(
                    _error(
                        request_id,
                        self.runtime_id,
                        "NOT_ACTIVE",
                        f"cannot signal the process group: {error}",
                    )
                )
                return
            connection.send(_response(request_id, self.runtime_id, {"type": "ok"}))
            return
        if kind == "kill_job":
            # The user's panel stop waits up to the grace period; a thread of its
            # own keeps this connection answering status and interrupt meanwhile.
            def stop(job_id: str = frame["jobId"]) -> None:
                if kill_job(job_id) or kill_call(job_id):
                    connection.send(
                        _response(request_id, self.runtime_id, {"type": "ok"})
                    )
                else:
                    connection.send(
                        _error(
                            request_id,
                            self.runtime_id,
                            "UNKNOWN_JOB",
                            f"{job_id} is not running",
                        )
                    )

            threading.Thread(target=stop, daemon=True).start()
            return
        if kind == "ack_job_notices":
            acknowledged = set(frame["jobIds"])
            with self._ended_lock:
                self._ended_jobs = [
                    item
                    for item in self._ended_jobs
                    if item["jobId"] not in acknowledged
                ]
            connection.send(_response(request_id, self.runtime_id, {"type": "ok"}))
            return
        if kind == "stop":
            self._log("lifecycle", "stop requested", None)
            connection.send(_response(request_id, self.runtime_id, {"type": "ok"}))
            self._shutdown()

    def _shutdown(self) -> None:
        listener = self.listener
        if listener is not None:
            try:
                listener.close()
            except OSError:
                pass
        try:
            os.unlink(self.socket_path)
        except OSError:
            pass
        os._exit(0)

    def _execute_loop(self) -> None:
        while True:
            connection, frame = self.jobs.get()
            try:
                self._handle_job(connection, frame)
            except BaseException:  # noqa: BLE001 - the executor thread must survive
                self._executing = False
                with self.state_lock:
                    self.active_execution_id = None

    def _handle_job(self, connection: Connection, frame: dict) -> None:
        execution_id = frame["executionId"]
        self._log("lifecycle", f"execute started: {execution_id}", execution_id)
        try:
            # The Cell marks only its exec() call as interruptible; the
            # pre-start check below still honours a request that arrived while
            # the job was waiting.
            with self.state_lock:
                interrupted_before_start = self._interrupt_requested == execution_id
                if interrupted_before_start:
                    self._interrupt_requested = None
            # An interrupted first cell must not bind the runtime. A bound
            # runtime must validate the session even when the cell is skipped.
            if self._session_id is not None or not interrupted_before_start:
                self._bind_session(frame["sessionId"])
                service_client.set_allowed(frame["services"])
            if interrupted_before_start:
                self._log(
                    "lifecycle",
                    f"interrupted before it ran: {execution_id}",
                    execution_id,
                )
                result = {"outputs": [], "outcome": {"kind": "interrupted"}}
            else:
                with self.journal.capture(execution_id):
                    result = self.cell.run(
                        frame["code"], execution_id, frame["showMaxBytes"]
                    )
        except BaseException as error:  # noqa: BLE001 - the runtime must answer
            # Clearing the flag first makes every later signal a no-op, so a
            # repeated interrupt cannot tear down the response path.
            self._executing = False
            result = self._escaped(error, execution_id)
        finally:
            self._executing = False
            self._deferred_interrupt = False
            with self.state_lock:
                if self._interrupt_requested == execution_id:
                    self._interrupt_requested = None
                self.active_execution_id = None
        self._log(
            "lifecycle",
            f"execute finished: {execution_id} outcome={result['outcome']['kind']}",
            execution_id,
        )
        connection.send(
            _response(
                frame["requestId"],
                self.runtime_id,
                {"type": "result", "executionId": execution_id, "result": result},
            )
        )

    def _bind_session(self, session_id: str) -> None:
        """The first execute sets SESSION_ID; it is never changed by the host again.

        The comparison uses the runtime's own copy: the model may rebind the
        name, and a later execute must not undo that. A different session id
        means the host sent this runtime another session's code, a host bug;
        the execution is refused as an internal error.
        """
        if self._session_id is None:
            self._session_id = session_id
            self.cell.namespace["SESSION_ID"] = session_id
        elif session_id != self._session_id:
            raise RuntimeError(
                f"execute for session {session_id!r} on a runtime set to session {self._session_id!r}"
            )

    def _escaped(self, error: BaseException, execution_id: str) -> dict:
        """Turn an escape from the cell runner into a result the host can trust."""
        try:
            self.journal.write(
                "internal_error",
                "".join(traceback.format_exception(error)),
                execution_id,
            )
        except JournalError:
            pass  # the journal already reported the failure on the runtime's stderr
        outcome = (
            {"kind": "interrupted"}
            if isinstance(error, KeyboardInterrupt)
            else {
                "kind": "internal_error",
                "runtimeId": self.runtime_id,
                "executionId": execution_id,
            }
        )
        return self.cell.result(outcome)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Watt Python runtime process.")
    parser.add_argument(
        "--runtime-id", required=True, help="host-assigned id: rt1_<lowercase uuid4>"
    )
    parser.add_argument("--socket", required=True, help="the Unix socket to listen on")
    parser.add_argument(
        "--log-dir",
        required=True,
        help="this runtime's own directory for its JSONL log",
    )
    parser.add_argument(
        "--services",
        required=True,
        help="the host-written manifest of the services to bind under svc",
    )
    args = parser.parse_args(argv)
    if not RUNTIME_ID.fullmatch(args.runtime_id):
        print(
            f"watt-code runtime: invalid runtime id {args.runtime_id!r}",
            file=sys.stderr,
        )
        return 2
    try:
        validate_socket_path(args.socket, args.runtime_id, root=SOCKET_ROOT)
    except SocketPathError as error:
        print(f"watt-code runtime: {error}", file=sys.stderr)
        return 1
    try:
        journal = Journal(args.log_dir, args.runtime_id)
    except (OSError, JournalError) as error:
        print(
            f"watt-code runtime: cannot open the log directory {args.log_dir}: {error}",
            file=sys.stderr,
        )
        return 1
    try:
        server = Server(args.runtime_id, args.socket, journal, args.services)
        return server.serve()
    except (OSError, ValueError, JournalError) as error:
        print(f"watt-code runtime: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
