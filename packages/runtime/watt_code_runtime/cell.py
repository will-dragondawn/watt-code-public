"""One persistent Python namespace; each cell returns a classified CellResult.

Classification follows the runtime sketch: an exception raised from a project
file inside this package is an internal error (only its ref reaches the model,
the full chain goes to the log); exceptions from the model's own code objects
and from third-party code are model errors whose visible traceback keeps only
the model's frames; `ModelVisibleError` is deliberately visible; interrupts and
`SystemExit` end the cell as `interrupted` without ending the runtime.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import os
import threading
import traceback

from journal import JournalError
from output import SHOW_LIMIT_CHOICES, ModelVisibleError, bind_show_to_llm

CELL_FILENAME = "<cell>"
PACKAGE_DIRECTORY = os.path.dirname(os.path.realpath(__file__))


def _is_internal(filename: str) -> bool:
    """Whether a frame's source file is a real file of this runtime package."""
    if not os.path.isabs(filename):
        return False
    real = os.path.realpath(filename)
    return real == PACKAGE_DIRECTORY or real.startswith(PACKAGE_DIRECTORY + os.sep)


def _origin(error: BaseException) -> str | None:
    """The innermost traceback frame's file: where the exception came from."""
    filename = None
    trace = error.__traceback__
    while trace is not None:
        filename = trace.tb_frame.f_code.co_filename
        trace = trace.tb_next
    return filename


def _summary(error: BaseException) -> str:
    """The final exception line only: no cause, context or sub-exception text."""
    return "".join(traceback.format_exception_only(type(error), error)).rstrip("\n")


def _syntax_traceback(error: SyntaxError) -> str:
    line = error.lineno or 0
    position = (
        f"line {line}, column {error.offset}"
        if error.offset is not None
        else f"line {line}"
    )
    lines = [
        "Traceback (most recent call last):",
        f'  File "{CELL_FILENAME}", line {line}',
    ]
    if error.text:
        lines.append("    " + error.text.rstrip("\n"))
    lines.append(f"{_summary(error)} ({position})")
    return "\n".join(lines)


def _model_traceback(error: BaseException) -> str:
    """Only the model's own code objects, then the final exception line."""
    frames = [
        frame
        for frame in traceback.extract_tb(error.__traceback__)
        if frame.filename == CELL_FILENAME
    ]
    lines = ["Traceback (most recent call last):"]
    lines.extend(
        line.rstrip("\n") for line in traceback.format_list(frames) if line.strip()
    )
    lines.append(_summary(error))
    return "\n".join(lines)


def _is_name_call(node: ast.AST, name: str) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == name
    )


def _print_reaches_stdio(call: ast.Call) -> bool:
    """False only for print(..., file=<something other than sys.stdout/sys.stderr>)."""
    for keyword in call.keywords:
        if keyword.arg == "file":
            target = keyword.value
            return (
                isinstance(target, ast.Attribute)
                and isinstance(target.value, ast.Name)
                and target.value.id == "sys"
                and target.attr in ("stdout", "stderr")
            )
    return True


def unshown_output(tree: ast.Module) -> bool:
    """Whether the cell tries an output that never reaches the model.

    Syntax only: a print() or help() call anywhere, a read_file() call whose
    result is dropped, or a last top-level statement that is a bare expression
    (not a call, await or constant).
    """
    for node in ast.walk(tree):
        if _is_name_call(node, "help"):
            return True
        if _is_name_call(node, "print") and _print_reaches_stdio(node):
            return True
        if isinstance(node, ast.Expr) and _is_name_call(node.value, "read_file"):
            return True
    last = tree.body[-1] if tree.body else None
    return isinstance(last, ast.Expr) and not isinstance(
        last.value, (ast.Call, ast.Await, ast.Constant)
    )


class Cell:
    """Run cells in a namespace kept for the runtime's lifetime."""

    def __init__(self, runtime_id: str, journal, execution_hook=None) -> None:
        self.runtime_id = runtime_id
        self.journal = journal
        self.execution_hook = execution_hook
        self.namespace: dict[str, object] = {"__name__": "__main__"}
        # The latest cell's output list (the server reads it if run() escapes),
        # and the running cell's list, None between cells. Each item is the
        # wire shape: {"text": ...} or {"image": <absolute path>}.
        self.outputs: list[dict[str, str]] = []
        # Whether the latest cell tried an output that does not reach the model.
        self.unshown = False
        self._active: list[dict[str, str]] | None = None
        # The running (or last) cell's execution id, for the command log.
        self.execution_id: str | None = None
        # One show_to_llm for the runtime's lifetime, so an alias such as
        # `emit = show_to_llm` keeps working.
        # The per-message limit of the execution in progress (from its frame).
        self._show_max_bytes = SHOW_LIMIT_CHOICES[0]
        self.show_to_llm = bind_show_to_llm(
            lambda text: self._deliver({"text": text}), lambda: self._show_max_bytes
        )

    def deliver_image(self, path: str) -> None:
        """Record one image_to_llm path, under the same rule as a show_to_llm line."""
        self._deliver({"image": path})

    def _deliver(self, item: dict[str, str]) -> None:
        """Keep an output item only if the running cell's own flow made it.

        The main thread runs one cell at a time, and asyncio tasks run on it
        and end with their cell, so a main-thread call during a cell belongs to
        that cell. Calls from any other thread, or between cells, are dropped:
        a line may go missing, but never lands in the wrong cell.
        """
        active = self._active
        if active is not None and threading.current_thread() is threading.main_thread():
            active.append(item)

    def run(self, code: str, execution_id: str, show_max_bytes: int) -> dict:
        """Execute one cell and return the CellResult wire shape.

        show_max_bytes is this execution's per-message limit for show_to_llm.
        """
        self._show_max_bytes = show_max_bytes
        outputs: list[dict[str, str]] = []
        self.outputs = outputs
        self.unshown = False
        self.execution_id = execution_id
        self._active = outputs
        self.namespace["show_to_llm"] = self.show_to_llm
        try:
            outcome = self._execute(code)
        except KeyboardInterrupt:
            outcome = {"kind": "interrupted"}
        except SystemExit:
            outcome = {"kind": "interrupted"}
        except ModelVisibleError as error:
            outcome = {"kind": "model_error", "traceback": str(error)}
        except BaseException as error:  # noqa: BLE001 - every escape is classified
            outcome = self._classify(error, execution_id)
        self._active = None
        return self.result(outcome)

    def result(self, outcome: dict) -> dict:
        """The latest cell's CellResult wire shape for ``outcome``."""
        result = {
            "outputs": list(self.outputs),
            "outcome": outcome,
        }
        if self.unshown:
            result["unshown"] = True
        return result

    def _execute(self, code: str) -> dict:
        try:
            # Top-level await is allowed; such a cell compiles to a coroutine.
            tree = compile(
                code,
                CELL_FILENAME,
                "exec",
                flags=ast.PyCF_ONLY_AST | ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
            )
            unshown = unshown_output(tree)
            compiled = compile(
                tree, CELL_FILENAME, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT
            )
        except SyntaxError as error:
            return {"kind": "model_error", "traceback": _syntax_traceback(error)}
        self.unshown = unshown
        # Only this call is interruptible: capture setup/teardown, classification
        # and serialization must never be torn down by a late SIGINT.
        try:
            if self.execution_hook is not None:
                self.execution_hook(True)
            if compiled.co_flags & inspect.CO_COROUTINE:
                # asyncio.run gives the cell its own loop and cancels any task
                # still pending when the cell ends, so no task outlives it.
                asyncio.run(eval(compiled, self.namespace))
            else:
                exec(compiled, self.namespace)
        finally:
            if self.execution_hook is not None:
                self.execution_hook(False)
        return {"kind": "ok"}

    def _classify(self, error: BaseException, execution_id: str) -> dict:
        if isinstance(error, Exception):
            origin = _origin(error)
            if origin is not None and not _is_internal(origin):
                return {"kind": "model_error", "traceback": _model_traceback(error)}
        return self._internal(error, execution_id)

    def _internal(self, error: BaseException, execution_id: str) -> dict:
        try:
            self.journal.write(
                "internal_error",
                "".join(traceback.format_exception(error)),
                execution_id,
            )
        except JournalError:
            pass  # the journal already reported the failure on the runtime's stderr
        return {
            "kind": "internal_error",
            "runtimeId": self.runtime_id,
            "executionId": execution_id,
        }
