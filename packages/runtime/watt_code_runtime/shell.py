"""`sh`: one command per fresh `bash -c`; the result stays in a Python variable.

Execution, environment and kill escalation follow the target DSH bash tool
(`packages/shell/bash-local`): a new `bash -c` per call, the model-friendly
environment overrides, a 120 s default timeout and SIGTERM then SIGKILL after a
3 s grace. The command runs in its own process group, so the runtime's SIGINT
never reaches it; `sh` ends that group itself on interrupt and on timeout.
"""

from __future__ import annotations

import errno
import math
import os
import selectors
import signal
import subprocess
import time
import uuid
from typing import Callable, ContextManager

from commands_log import CommandsLog, LineWriter
from output import ModelVisibleError

MODEL_FRIENDLY_ENV = {
    "NO_COLOR": "1",
    "TERM": "dumb",
    "PAGER": "cat",
    "GIT_PAGER": "cat",
}
DEFAULT_TIMEOUT = 120
GRACE_SECONDS = 3.0
READ_CHUNK = 65536

SH_DOC = """\
sh(command: str, *, cwd: str | os.PathLike[str] | None = None, timeout: float | None = 120) -> subprocess.CompletedProcess[str]
Run one command with a fresh `bash -c`: pipes, `&&` and redirects work; shell state does not carry over to the next call. A nonzero exit code is returned, not raised. On timeout (seconds; None for no limit) subprocess.TimeoutExpired is raised. stdin is empty.
    r = sh(r'''rg -n 'def parse' src | head -20''')
    show_to_llm(r.stdout, size=1500)"""


# Raised from inside this package, these would classify as internal errors;
# the mixin keeps them model-visible while `except TypeError` etc. still work.
class _ArgumentTypeError(TypeError, ModelVisibleError):
    pass


class _ArgumentValueError(ValueError, ModelVisibleError):
    pass


class _CwdNotFoundError(FileNotFoundError, ModelVisibleError):
    pass


TIMEOUT_HINT = (
    "For long-running commands use sh_bg(...) and then call the wait tool; "
    "you will be woken when the job ends."
)


class _TimeoutExpired(subprocess.TimeoutExpired, ModelVisibleError):
    def __str__(self) -> str:
        return f"{super().__str__()} {TIMEOUT_HINT}"


class _Expired(Exception):
    """The deadline passed while collecting output."""


# Process groups of commands still running; an explicit runtime stop kills them.
_active_groups: set[int] = set()


def kill_active_groups() -> None:
    """SIGKILL every running command's group (the runtime is about to exit)."""
    for pgid in list(_active_groups):
        _signal_group(pgid, signal.SIGKILL)


def _resolve_cwd(root: str, cwd: object) -> str:
    if cwd is None:
        return root
    try:
        path = os.fspath(cwd)
    except TypeError:
        raise _ArgumentTypeError(
            "sh(cwd=...) must be a str, an os.PathLike or None"
        ) from None
    if not isinstance(path, str):
        raise _ArgumentTypeError("sh(cwd=...) must be a str, an os.PathLike or None")
    directory = os.path.join(root, path)  # an absolute cwd replaces the root
    if not os.path.isdir(directory):
        raise _CwdNotFoundError(
            errno.ENOENT, "sh(cwd=...) is not an existing directory", directory
        )
    return directory


def _check_timeout(timeout: object) -> float | None:
    if timeout is None:
        return None
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise _ArgumentTypeError("sh(timeout=...) must be a number of seconds or None")
    if not (timeout > 0 and math.isfinite(timeout)):
        raise _ArgumentValueError(
            "sh(timeout=...) must be a positive, finite number of seconds"
        )
    return timeout  # kept as given, like subprocess.run's TimeoutExpired.timeout


def _signal_group(pgid: int, signum: int) -> None:
    try:
        os.killpg(pgid, signum)
    except ProcessLookupError:
        pass  # the group is already gone


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _collect(
    process: subprocess.Popen, chunks: dict, writers: dict, deadline: float | None
) -> None:
    """Drain both pipes to EOF (logging each line), then reap bash; raise _Expired at the deadline."""
    with selectors.DefaultSelector() as selector:
        for pipe in chunks:
            selector.register(pipe, selectors.EVENT_READ)
        while selector.get_map():
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                raise _Expired
            for key, _ in selector.select(remaining):
                data = os.read(key.fd, READ_CHUNK)
                if data:
                    chunks[key.fileobj].append(data)
                    writers[key.fileobj].feed(data)
                else:
                    selector.unregister(key.fileobj)
    remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
    try:
        process.wait(remaining)
    except subprocess.TimeoutExpired:
        raise _Expired from None


def _terminate(process: subprocess.Popen) -> None:
    """SIGTERM the group, give it the grace period, then SIGKILL what is left."""
    pgid = process.pid
    _signal_group(pgid, signal.SIGTERM)
    deadline = time.monotonic() + GRACE_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None and not _group_alive(pgid):
            return
        time.sleep(0.02)
    _signal_group(pgid, signal.SIGKILL)
    process.wait()


def bind_sh(
    session_root: str,
    defer_interrupts: Callable[[], ContextManager[None]],
    *,
    commands_log: CommandsLog,
    current_execution: Callable[[], str | None],
) -> Callable[..., subprocess.CompletedProcess[str]]:
    """Bind `sh` to the session root, the interrupt guard and the command log."""

    def sh(
        command: str,
        *,
        cwd: str | os.PathLike[str] | None = None,
        timeout: float | None = DEFAULT_TIMEOUT,
    ) -> subprocess.CompletedProcess[str]:
        if not isinstance(command, str):
            raise _ArgumentTypeError("sh(command) must be a str")
        directory = _resolve_cwd(session_root, cwd)
        limit = _check_timeout(timeout)
        environment = {**os.environ, **MODEL_FRIENDLY_ENV}
        command_id = f"cm1_{uuid.uuid4()}"
        execution_id = current_execution()
        started = time.monotonic()
        commands_log.write(
            command_id, execution_id, f"start cwd={directory} $ {command}"
        )
        ending = "error"

        # The child must never exist without this frame holding its handle: an
        # interrupt during spawn stays pending until the cleanup try is entered.
        guard = defer_interrupts()
        guard.__enter__()
        try:
            process = subprocess.Popen(
                ["bash", "-c", command],
                cwd=directory,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except BaseException as error:
            commands_log.write(
                command_id,
                execution_id,
                f"end error {time.monotonic() - started:.1f}s",
            )
            guard.__exit__(type(error), error, error.__traceback__)
            raise
        _active_groups.add(process.pid)
        chunks: dict = {process.stdout: [], process.stderr: []}
        writers = {
            process.stdout: LineWriter(commands_log, command_id, execution_id, "out"),
            process.stderr: LineWriter(commands_log, command_id, execution_id, "err"),
        }
        try:
            try:
                guard.__exit__(None, None, None)  # a pending interrupt lands here
                deadline = None if limit is None else time.monotonic() + limit
                _collect(process, chunks, writers, deadline)
                ending = f"exit={process.returncode}"
            except BaseException as error:
                if isinstance(error, _Expired):
                    ending = "timeout"
                elif isinstance(error, KeyboardInterrupt):
                    ending = "interrupted"
                with (
                    defer_interrupts()
                ):  # a repeated SIGINT cannot cut the cleanup short
                    _terminate(process)
                if isinstance(error, _Expired):
                    raise _TimeoutExpired(
                        command,
                        limit,
                        output=b"".join(chunks[process.stdout]).decode(
                            "utf-8", "replace"
                        ),
                        stderr=b"".join(chunks[process.stderr]).decode(
                            "utf-8", "replace"
                        ),
                    ) from None
                raise
        finally:
            _active_groups.discard(process.pid)
            for writer in writers.values():
                writer.flush()
            commands_log.write(
                command_id,
                execution_id,
                f"end {ending} {time.monotonic() - started:.1f}s",
            )
            process.stdout.close()
            process.stderr.close()
        return subprocess.CompletedProcess(
            command,
            process.returncode,
            b"".join(chunks[process.stdout]).decode("utf-8", "replace"),
            b"".join(chunks[process.stderr]).decode("utf-8", "replace"),
        )

    sh.__doc__ = SH_DOC
    return sh
