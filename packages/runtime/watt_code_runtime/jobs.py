"""`sh_bg`: a command in the background, returned at once as a `Job`.

Execution, cwd, environment, stdin and process group are F2's `sh`. A job
outlives the cell that started it; it ends only when bash exits, the model
calls `kill()`, the host stops it (the user's panel stop), its optional
`timeout` runs out, or the runtime stops. Output goes to `jobs/<id>.stdout|.stderr` (capped at
JOB_FILE_LIMIT each) and to `commands.log`. A waiter thread reaps bash and sets
`returncode`; two reader threads drain the pipes independently, so a
grandchild holding a pipe never delays `returncode`. When bash exits on its own
(cause "finished"), after a host stop (cause "stopped") or at its timeout
(cause "timeout"), `on_ended` is called once; a model `kill()` and a runtime
stop send nothing.

`jobs()` lists the running jobs of both kinds, these and the background calls
of `svc_bg`, in the order they were started.
"""

from __future__ import annotations

import itertools
import json
import os
import select
import signal
import subprocess
import threading
import time
import uuid
import weakref
from typing import Callable, ContextManager

import background_calls
from commands_log import CommandsLog, LineWriter
from shell import (
    GRACE_SECONDS,
    MODEL_FRIENDLY_ENV,
    READ_CHUNK,
    _active_groups,
    _ArgumentTypeError,
    _ArgumentValueError,
    _group_alive,
    _resolve_cwd,
    _signal_group,
)

JOB_FILE_LIMIT = 64 * 1024 * 1024
# How often a reader looks at its pipe while it is empty, and how long the end
# of a job waits at most for output still arriving (a grandchild that keeps
# writing must not hold the end back forever).
READER_POLL_SECONDS = 0.05
READER_WAIT_LIMIT_SECONDS = 10.0
# The job history index next to commands.log: one JSON line when a job starts
# and one when it ends. It outlives the runtime, so the panel can list past jobs
# (their logs are their lines in commands.log).
INDEX_NAME = "jobs.jsonl"
_index_lock = threading.Lock()
# Start order across both kinds of background job; time stamps are too coarse.
_sequence = itertools.count()
_sequence_lock = threading.Lock()


def next_sequence() -> int:
    with _sequence_lock:
        return next(_sequence)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _index(path: str, record: dict) -> None:
    line = (json.dumps({"v": 1, **record}, ensure_ascii=False) + "\n").encode("utf-8")
    with _index_lock:
        try:
            with open(path, "ab") as handle:
                handle.write(line)
        except OSError:
            pass  # the panel loses one history line; the job itself is unaffected


SH_BG_DOC = """\
sh_bg(command: str, *, purpose: str, cwd: str | os.PathLike[str] | None = None, timeout: float | None = None) -> Job
Start a command in the background with a fresh `bash -c` and return at once. `purpose` is one short sentence shown to the user. Without `timeout` it runs until it ends; with `timeout` (seconds) a job still running then is killed: the notice says it timed out and job.stdout holds only what was written before; job.returncode is negative unless the command caught SIGTERM and exited on its own.
    job.returncode            None while it runs, then the exit code
    job.stdout, job.stderr    the output so far, as str (not streams)
    job.kill()                end it and everything it started
    jobs() -> list            the running jobs: Job objects from sh_bg and call objects from svc_bg
    job = sh_bg(r'''make test 2>&1''', purpose="run the test suite")
    show_to_llm(job.stdout[-2000:], size=2000)"""

# Running jobs, oldest first; also what keeps a running Job alive.
_running: dict[str, "Job"] = {}
_running_lock = threading.Lock()


def _unlink(*paths: str) -> None:
    for path in paths:
        try:
            os.unlink(path)
        except OSError:
            pass


class Job:
    """A background command started with sh_bg. Reads never consume anything."""

    def __init__(
        self,
        job_id: str,
        args: str,
        purpose: str,
        process: subprocess.Popen,
        stdout_path: str,
        stderr_path: str,
        started_at: str,
        defer_interrupts: Callable[[], ContextManager[None]],
    ) -> None:
        self.id = job_id
        self.args = args
        self.purpose = purpose
        self.stdout_path = stdout_path
        self.stderr_path = stderr_path
        self.started_at = started_at
        self._process = process
        self._returncode: int | None = None
        self._exited = threading.Event()
        # "model", "host" or "timeout" once someone ends it; the first wins.
        self._stopper: str | None = None
        self._sequence = next_sequence()
        self._timer: threading.Timer | None = None
        self._defer_interrupts = defer_interrupts

    @property
    def returncode(self) -> int | None:
        """None until bash exits; then its exit code (negative for a signal), like Popen.returncode."""
        return self._returncode

    @property
    def stdout(self) -> str:
        """Everything written to stdout so far, UTF-8 with replacement. Any number of reads."""
        return _read_text(self.stdout_path)

    @property
    def stderr(self) -> str:
        """Everything written to stderr so far, UTF-8 with replacement. Any number of reads."""
        return _read_text(self.stderr_path)

    def kill(self) -> None:
        """End the whole process group (SIGTERM, 3 s, SIGKILL). No notice is sent."""
        with self._defer_interrupts():
            self._end("model")

    def _end(self, stopper: str) -> bool:
        """Terminate the group unless bash already exited; False when it had."""
        if self._exited.is_set():
            return False
        if self._stopper is None:
            self._stopper = stopper
        pgid = self._process.pid
        _signal_group(pgid, signal.SIGTERM)
        deadline = time.monotonic() + GRACE_SECONDS
        while time.monotonic() < deadline:
            if self._exited.is_set() and not _group_alive(pgid):
                return True
            time.sleep(0.02)
        _signal_group(pgid, signal.SIGKILL)
        self._exited.wait()
        return True

    def __repr__(self) -> str:
        return f"Job(id={self.id!r}, purpose={self.purpose!r}, returncode={self._returncode!r})"


def _read_text(path: str) -> str:
    try:
        with open(path, "rb") as handle:
            return handle.read().decode("utf-8", "replace")
    except FileNotFoundError:
        return ""


def kill_job(job_id: str) -> bool:
    """Host stop (the user's panel): end a running job; False when it is not running."""
    with _running_lock:
        job = _running.get(job_id)
    if job is None:
        return False
    return job._end("host")


def running_jobs() -> list[Job]:
    with _running_lock:
        return list(_running.values())


def running() -> list:
    """Running jobs of both kinds, oldest first: `Job`s and background call records."""
    return sorted(
        [*running_jobs(), *background_calls.running_calls()],
        key=lambda item: item._sequence,
    )


def bind_sh_bg(
    session_root: str,
    defer_interrupts: Callable[[], ContextManager[None]],
    commands_log: CommandsLog,
    runtime_dir: str,
    on_ended: Callable[[str, str], None],
    current_execution: Callable[[], str | None],
) -> tuple[Callable[..., Job], Callable[[], list[Job]]]:
    """Bind `sh_bg` and `jobs` for the Cell namespace."""
    jobs_dir = os.path.join(runtime_dir, "jobs")
    index_path = os.path.join(runtime_dir, INDEX_NAME)

    def sh_bg(
        command: str,
        *,
        purpose: str,
        cwd: str | os.PathLike[str] | None = None,
        timeout: float | None = None,
    ) -> Job:
        if not isinstance(command, str):
            raise _ArgumentTypeError("sh_bg(command) must be a str")
        if not isinstance(purpose, str):
            raise _ArgumentTypeError(
                "sh_bg(purpose=...) must be a str: one short sentence"
            )
        if purpose.strip() == "":
            raise _ArgumentValueError(
                "sh_bg(purpose=...) must not be empty: one short sentence"
            )
        background_calls.check_timeout("sh_bg", timeout)
        directory = _resolve_cwd(session_root, cwd)
        environment = {**os.environ, **MODEL_FRIENDLY_ENV}
        job_id = f"jb1_{uuid.uuid4()}"
        execution_id = current_execution()
        os.makedirs(jobs_dir, exist_ok=True)
        stdout_path = os.path.join(jobs_dir, f"{job_id}.stdout")
        stderr_path = os.path.join(jobs_dir, f"{job_id}.stderr")
        started_at = _now()
        commands_log.write(
            job_id, execution_id, f"start cwd={directory} purpose={purpose} $ {command}"
        )

        # Register before leaving the guard: an interrupt during spawn may end
        # the cell, but never leaves a running job nobody tracks.
        with defer_interrupts():
            process = subprocess.Popen(
                ["bash", "-c", command],
                cwd=directory,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            job = Job(
                job_id,
                command,
                purpose,
                process,
                stdout_path,
                stderr_path,
                started_at,
                defer_interrupts,
            )
            with _running_lock:
                _running[job_id] = job
            _active_groups.add(process.pid)
            weakref.finalize(job, _unlink, stdout_path, stderr_path)
            readers: list[_Reader] = []
            for pipe, path, tag in (
                (process.stdout, stdout_path, "out"),
                (process.stderr, stderr_path, "err"),
            ):
                reader = _Reader()
                threading.Thread(
                    target=_drain,
                    args=(
                        pipe,
                        path,
                        LineWriter(commands_log, job_id, execution_id, tag),
                        commands_log,
                        job_id,
                        execution_id,
                        job._exited,
                        reader,
                    ),
                    name=f"watt-code-job-{tag}",
                    daemon=True,
                ).start()
                readers.append(reader)
            _index(
                index_path,
                {
                    "event": "start",
                    "id": job_id,
                    "args": command,
                    "purpose": purpose,
                    "cwd": directory,
                    "executionId": execution_id,
                    "startedAt": started_at,
                },
            )
            if timeout is not None:
                job._timer = threading.Timer(timeout, job._end, ("timeout",))
                job._timer.daemon = True
                job._timer.start()
            threading.Thread(
                target=_wait,
                args=(job, commands_log, execution_id, on_ended, index_path, readers),
                name="watt-code-job-wait",
                daemon=True,
            ).start()
        return job

    def jobs() -> list:
        return [item if isinstance(item, Job) else item.future for item in running()]

    sh_bg.__doc__ = SH_BG_DOC
    jobs.__doc__ = "jobs() -> list\nThe background jobs that are still running, oldest first: Job objects from sh_bg() and call objects from svc_bg()."
    return sh_bg, jobs


class _Reader:
    """What a job's end waits on for one pipe.

    `quiet` is set at EOF, or once the pipe stayed empty for a whole poll that
    ended after bash exited. `busy` is held while a chunk already read is being
    written out.
    """

    def __init__(self) -> None:
        self.quiet = threading.Event()
        self.busy = threading.Lock()


def _drain(
    pipe,
    path: str,
    writer: LineWriter,
    commands_log: CommandsLog,
    job_id: str,
    execution_id: str | None,
    exited: threading.Event,
    reader: _Reader,
) -> None:
    """Copy one pipe to its job file (up to the cap) and to commands.log, until EOF.

    Goes quiet once everything bash wrote is written out, even if a grandchild
    still holds the pipe open without writing; an unfinished last line is
    logged first, so the end line comes after it.
    """
    written = 0
    capped = False
    try:
        with open(path, "wb", buffering=0) as handle:
            while True:
                readable, _, _ = select.select([pipe], [], [], READER_POLL_SECONDS)
                if not readable:
                    if exited.is_set() and not reader.quiet.is_set():
                        writer.flush()
                        reader.quiet.set()
                    continue
                with reader.busy:
                    data = os.read(pipe.fileno(), READ_CHUNK)
                    if not data:
                        break
                    writer.feed(data)
                    if capped:
                        continue
                    room = JOB_FILE_LIMIT - written
                    handle.write(data[:room])
                    written += min(len(data), room)
                    if len(data) > room:
                        capped = True
                        commands_log.write(
                            job_id,
                            execution_id,
                            f"note job file capped at {JOB_FILE_LIMIT // (1024 * 1024)}MB: {os.path.basename(path)}",
                        )
    except OSError:
        pass  # the job keeps running; its output is still in commands.log
    finally:
        writer.flush()
        pipe.close()
        reader.quiet.set()


def _wait(
    job: Job,
    commands_log: CommandsLog,
    execution_id: str | None,
    on_ended: Callable[[str, str], None],
    index_path: str,
    readers: list[_Reader],
) -> None:
    """Reap bash, publish returncode, and announce the end unless the model killed it."""
    started = time.monotonic()
    returncode = job._process.wait()
    if job._timer is not None:
        job._timer.cancel()
    job._returncode = returncode
    _active_groups.discard(job._process.pid)
    with _running_lock:
        _running.pop(job.id, None)
    job._exited.set()
    # Wait until the readers have written out everything bash wrote, so the end
    # line follows the output in commands.log and a notice never arrives before
    # the output is complete.
    # Past the limit (a descendant keeps writing), the chunk a reader already
    # holds is still written out first: what was read is never announced unwritten.
    deadline = time.monotonic() + READER_WAIT_LIMIT_SECONDS
    for reader in readers:
        if not reader.quiet.wait(max(0.0, deadline - time.monotonic())):
            with reader.busy:
                pass
    endings = {"model": "killed", "host": "stopped", "timeout": "timeout"}
    ending = endings.get(job._stopper or "", f"exit={returncode}")
    commands_log.write(
        job.id, execution_id, f"end {ending} {time.monotonic() - started:.1f}s"
    )
    _index(
        index_path,
        {
            "event": "end",
            "id": job.id,
            "ending": endings.get(job._stopper or "", "exit"),
            "returncode": returncode,
            "endedAt": _now(),
        },
    )
    if job._stopper == "model":
        return
    on_ended(
        job.id,
        {"host": "stopped", "timeout": "timeout"}.get(job._stopper or "", "finished"),
    )
