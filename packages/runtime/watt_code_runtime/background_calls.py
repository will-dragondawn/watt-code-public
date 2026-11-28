"""`svc_bg`: a coroutine in the background, returned at once as a Future.

The coroutine runs on one event loop that lives in a daemon thread for the
runtime's lifetime, so it outlives the cell and the turn that started it. The
returned object is a plain `concurrent.futures.Future` (plus `id` and
`purpose`) that behaves like the one `asyncio.run_coroutine_threadsafe`
returns; the task is created here, so every way a call can end, including a
cancel before it started, passes one settle point. A background call is a
background job: same id scheme, same `on_ended` as `sh_bg`, and `jobs()` and
the host's status list both kinds.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import inspect
import os
import threading
import time
import uuid
from typing import Callable, ContextManager

import jobs
from commands_log import CommandsLog
from shell import _ArgumentTypeError, _ArgumentValueError

# True inside a task svc_bg started, and in the tasks that task creates.
in_background: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "watt_code_in_background", default=False
)

# The id of the call a task belongs to: set in the task svc_bg started and
# inherited by the tasks that task creates.
_owner: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "watt_code_background_call", default=None
)

# Running calls by id; also what keeps a running call's record alive.
_running: dict[str, "_Call"] = {}
_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None

SVC_BG_DOC = """\
svc_bg(coro, *, purpose: str, timeout: float | None = None) -> concurrent.futures.Future
Run a coroutine in the background and return at once; it keeps running after the cell and the turn end, and you get a notice when it ends. Pass the call without `await`. `purpose` is one short sentence shown to the user. With `timeout` (seconds) a call still running then is cancelled: the notice says it timed out and result() raises TimeoutError.
    call.done()               False until it ends or you cancel it
    call.result()             the return value, or raises what the coroutine raised; it blocks until the call ends, so read it after the notice
    call.cancel()             stop it; result() then raises concurrent.futures.CancelledError
    call.id                   the id the notice carries
    call = svc_bg(ask(AskRequest(question="...")), purpose="look up the earlier decision")
For several calls, write one `async def` that gathers them and pass it to svc_bg. Do not `await` the returned object or wrap it with asyncio.wrap_future. show_to_llm inside the coroutine is dropped."""


class _Call:
    """One submitted call, from svc_bg until its task has really ended."""

    def __init__(
        self,
        future: concurrent.futures.Future,
        name: str,
        execution_id: str | None,
        timeout: float | None,
    ) -> None:
        self.id: str = future.id
        self.purpose: str = future.purpose
        self.future = future
        self.name = name
        self.execution_id = execution_id
        self.timeout = timeout
        self.started_at = jobs._now()
        self.started = time.monotonic()
        self._sequence = jobs.next_sequence()
        self.stopper: str | None = None  # "host" once the user's panel stopped it
        self.task: asyncio.Task | None = None
        self.scope: asyncio.Timeout | None = None

    @property
    def cancelling(self) -> bool:
        """The model cancelled it and its task has not ended yet."""
        return self.future.cancelled()


def check_timeout(function: str, timeout: object) -> None:
    """The `timeout` rule shared by sh_bg and svc_bg: None or a positive number."""
    message = f"{function}(timeout=...) must be a positive number of seconds, or None"
    if timeout is None:
        return
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise _ArgumentTypeError(message)
    if not timeout > 0:
        raise _ArgumentValueError(message)


def _run(loop: asyncio.AbstractEventLoop) -> None:
    asyncio.set_event_loop(loop)
    while True:
        try:
            loop.run_forever()
        except SystemExit, KeyboardInterrupt:
            continue  # one coroutine must not take the loop away
        return


def _background_loop() -> asyncio.AbstractEventLoop:
    """The one background loop; published only once its thread is running."""
    global _loop
    with _lock:
        if _loop is None:
            loop = asyncio.new_event_loop()
            try:
                threading.Thread(
                    target=_run, args=(loop,), name="watt-code-svc-bg", daemon=True
                ).start()
            except BaseException:
                loop.close()  # the next call tries again
                raise
            _loop = loop
        return _loop


def kill_call(job_id: str) -> bool:
    """Host stop (the user's panel): cancel a running call.

    False when it is not running, or when the model already cancelled it: the
    first request to stop a call is the one that counts.
    """
    with _lock:
        call = _running.get(job_id)
        loop = _loop
    if call is None or loop is None or call.future.cancelled():
        return False
    call.stopper = "host"
    loop.call_soon_threadsafe(_cancel_task, call)
    return True


def running_calls() -> list[_Call]:
    with _lock:
        return list(_running.values())


def _cancel_task(call: _Call) -> None:
    if call.task is not None:  # not created yet: _start cancels it
        call.task.cancel()


async def _limited(call: _Call, coro):
    remaining = call.timeout - (time.monotonic() - call.started)
    async with asyncio.timeout(remaining) as call.scope:
        return await coro


def bind_svc_bg(
    defer_interrupts: Callable[[], ContextManager[None]],
    commands_log: CommandsLog,
    runtime_dir: str,
    on_ended: Callable[[str, str], None],
    current_execution: Callable[[], str | None],
) -> Callable[..., concurrent.futures.Future]:
    """Bind `svc_bg` for the Cell namespace."""
    index_path = os.path.join(runtime_dir, jobs.INDEX_NAME)

    def _settle(call: _Call, coro, task: asyncio.Task) -> None:
        """The task has ended: hand the outcome to the Future and account for it, once."""
        future = call.future
        cancelled_before = future.cancelled()
        if task.cancelled():
            future.cancel()
            error = None
        else:
            error = task.exception()
        # As run_coroutine_threadsafe does: False when the Future is cancelled.
        delivered = future.set_running_or_notify_cancel()
        if delivered and error is not None:
            future.set_exception(error)
        elif delivered:
            future.set_result(task.result())
        coro.close()  # never started when the task was cancelled first
        # As asyncio.run does for a cell: what the call started ends with it
        # (a gather whose first failure left the other calls running).
        for other in asyncio.all_tasks(task.get_loop()):
            if not other.done() and other.get_context().get(_owner) == call.id:
                other.cancel()
        by_model = cancelled_before or not (task.cancelled() or delivered)
        if by_model and call.stopper != "host":
            ending, word, cause = "cancelled", "cancelled", None
        elif task.cancelled() and call.stopper == "host":
            ending, word, cause = "stopped", "stopped", "stopped"
        elif (
            isinstance(error, TimeoutError)
            and call.scope is not None
            and call.scope.expired()
        ):
            ending, word, cause = "timeout", "timeout", "timeout"
        elif task.cancelled():
            ending, word, cause = "cancelled", "cancelled", "finished"
        elif error is None:
            ending, word, cause = "returned", "returned", "finished"
        else:
            ending, word, cause = "raised", f"raised {type(error).__name__}", "finished"
        with _lock:
            _running.pop(call.id, None)
        commands_log.write(
            call.id,
            call.execution_id,
            f"end {word} {time.monotonic() - call.started:.1f}s",
        )
        jobs._index(
            index_path,
            {"event": "end", "id": call.id, "ending": ending, "endedAt": jobs._now()},
        )
        if cause is not None:
            on_ended(call.id, cause)

    def _start(call: _Call, coro) -> None:
        # This callback's own context; the task copies it.
        in_background.set(True)
        _owner.set(call.id)
        call.task = asyncio.get_running_loop().create_task(
            coro if call.timeout is None else _limited(call, coro)
        )
        call.task.add_done_callback(lambda task: _settle(call, coro, task))
        if call.future.cancelled() or call.stopper == "host":
            call.task.cancel()

    def svc_bg(
        coro, *, purpose: str, timeout: float | None = None
    ) -> concurrent.futures.Future:
        if not inspect.iscoroutine(coro):
            raise _ArgumentTypeError(
                "svc_bg(coro) must be a coroutine: call the async function without await, "
                'e.g. svc_bg(ask(request), purpose="...")'
            )
        try:
            if not isinstance(purpose, str):
                raise _ArgumentTypeError(
                    "svc_bg(purpose=...) must be a str: one short sentence"
                )
            if purpose.strip() == "":
                raise _ArgumentValueError(
                    "svc_bg(purpose=...) must not be empty: one short sentence"
                )
            check_timeout("svc_bg", timeout)
        except BaseException:
            coro.close()
            raise
        # Everything in one guarded step: an interrupt may end the cell, but
        # never leaves a submitted call nobody tracks or a loop nobody runs.
        with defer_interrupts():
            try:
                loop = _background_loop()
            except BaseException:
                coro.close()
                raise
            future: concurrent.futures.Future = concurrent.futures.Future()
            future.id = f"jb1_{uuid.uuid4()}"
            future.purpose = purpose
            call = _Call(future, coro.__qualname__, current_execution(), timeout)
            with _lock:
                _running[call.id] = call
            commands_log.write(
                call.id,
                call.execution_id,
                f"start purpose={purpose} svc_bg {call.name}",
            )
            jobs._index(
                index_path,
                {
                    "event": "start",
                    "kind": "call",
                    "id": call.id,
                    "args": call.name,
                    "purpose": purpose,
                    "executionId": call.execution_id,
                    "startedAt": call.started_at,
                },
            )

            def on_future_done(done: concurrent.futures.Future) -> None:
                if done.cancelled():
                    loop.call_soon_threadsafe(_cancel_task, call)

            future.add_done_callback(on_future_done)
            loop.call_soon_threadsafe(_start, call, coro)
        return future

    svc_bg.__doc__ = SVC_BG_DOC
    return svc_bg
