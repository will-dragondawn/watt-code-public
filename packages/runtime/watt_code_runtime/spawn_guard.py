"""Refuse process spawning written directly in cell code; sh/sh_bg are the way.

`install()` replaces Python's process-starting entry points with guarded
versions. A guarded call walks the stack outward from its caller, skipping
frames that belong to the process machinery itself (subprocess, os, pty,
asyncio, multiprocessing, concurrent.futures, and this module); when the first
remaining frame is the model's own cell code, the call is refused with a
model-visible error. A library imported by the cell that spawns internally,
and sh/sh_bg themselves, are let through. This is a guard rail for ordinary
use, not a security boundary (ctypes and the like are not covered).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import multiprocessing
import multiprocessing.process
import os
import pty
import subprocess
import sys

from output import ModelVisibleError

CELL_FILENAME = "<cell>"


class SpawnDisabledError(PermissionError, ModelVisibleError):
    """Raised for a process spawn written directly in cell code."""


def _directory(module) -> str:
    return os.path.dirname(os.path.realpath(module.__file__)) + os.sep


_MACHINERY_FILES = {
    os.path.realpath(subprocess.__file__),
    os.path.realpath(os.__file__),
    os.path.realpath(pty.__file__),
    os.path.realpath(__file__),
}
_MACHINERY_DIRECTORIES = (
    _directory(asyncio),
    _directory(multiprocessing),
    _directory(concurrent.futures),
)


def _is_machinery(filename: str) -> bool:
    if not os.path.isabs(filename):
        return False
    real = os.path.realpath(filename)
    return real in _MACHINERY_FILES or real.startswith(_MACHINERY_DIRECTORIES)


def _check(name: str) -> None:
    frame = sys._getframe(2)  # the caller of the guarded entry point
    while frame is not None and _is_machinery(frame.f_code.co_filename):
        frame = frame.f_back
    if frame is not None and frame.f_code.co_filename == CELL_FILENAME:
        raise SpawnDisabledError(
            f"{name} is disabled in the command center; run commands with sh() or sh_bg()."
        )


def _guard_function(module, attribute: str, qualified: str) -> None:
    original = getattr(module, attribute, None)
    if original is None:
        return

    def guarded(*args, **kwargs):
        _check(qualified)
        return original(*args, **kwargs)

    guarded.__name__ = getattr(original, "__name__", attribute)
    guarded.__qualname__ = getattr(original, "__qualname__", attribute)
    guarded.__doc__ = getattr(original, "__doc__", None)
    guarded.__wrapped__ = original
    setattr(module, attribute, guarded)


_OS_FUNCTIONS = (
    "system",
    "popen",
    "spawnl",
    "spawnle",
    "spawnlp",
    "spawnlpe",
    "spawnv",
    "spawnve",
    "spawnvp",
    "spawnvpe",
    "posix_spawn",
    "posix_spawnp",
    "fork",
    "forkpty",
    "execl",
    "execle",
    "execlp",
    "execlpe",
    "execv",
    "execve",
    "execvp",
    "execvpe",
)

_installed = False


def install() -> None:
    """Guard the entry points once per process (the runtime calls it at start)."""
    global _installed
    if _installed:
        return
    _installed = True

    original_popen = subprocess.Popen

    class Popen(original_popen):  # keeps isinstance() and subclassing working
        def __init__(self, *args, **kwargs):
            _check("subprocess.Popen")
            super().__init__(*args, **kwargs)

    Popen.__module__ = original_popen.__module__
    Popen.__qualname__ = original_popen.__qualname__
    Popen.__doc__ = original_popen.__doc__
    subprocess.Popen = Popen
    for name in _OS_FUNCTIONS:
        _guard_function(os, name, f"os.{name}")
    _guard_function(pty, "spawn", "pty.spawn")
    # multiprocessing's default "spawn" start method reaches the low-level
    # fork_exec directly, so guard the one place every start method passes.
    _guard_function(
        multiprocessing.process.BaseProcess, "start", "multiprocessing.Process.start"
    )
