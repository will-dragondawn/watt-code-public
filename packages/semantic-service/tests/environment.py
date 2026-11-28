"""Puts a test file's process onto the service's own Python environment.

The entry script runs every test file on whatever Python started it; the
service's packages (pydantic, openai, mcp) live only in the environment built
from ``packages/semantic-service/requirements.lock``. A test file calls
``enter()`` before importing any of them: the process is replaced by the same
command on that environment's Python. Without the pinned Python or uv the file
reports one skipped test instead.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import shutil
import sys
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
ROOT = PACKAGE.parents[1]
LOCK = PACKAGE / "requirements.lock"
# The same interpreter the target-DSH tests pin (tests/acceptance/integration/helpers/f1_env.py).
PINNED_PYTHON = Path(
    os.environ.get(
        "WATT_CODE_TEST_PYTHON", "/opt/homebrew/opt/python@3.14/bin/python3.14"
    )
)

sys.path.insert(0, str(ROOT / "scripts"))
import runtime_env  # noqa: E402


def python() -> Path:
    """The environment's Python, built first when missing; one build at a time."""
    runtime_env.CACHE.mkdir(parents=True, exist_ok=True)
    with open(runtime_env.CACHE / "semantic-service-env.lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        return runtime_env.ensure(str(PINNED_PYTHON), LOCK)


def missing() -> str | None:
    if not PINNED_PYTHON.is_file():
        return f"pinned Python {PINNED_PYTHON} is missing"
    if shutil.which("uv") is None:
        return "uv is missing"
    return None


def enter() -> None:
    digest = hashlib.sha256(LOCK.read_bytes()).hexdigest()
    if (
        Path(sys.prefix).resolve()
        == (runtime_env.CACHE / "runtime-env" / digest).resolve()
    ):
        sys.path.insert(0, str(PACKAGE))
        return
    reason = missing()
    if reason is not None:
        skipped = unittest.FunctionTestCase(lambda: None)
        skipped.setUp = lambda: skipped.skipTest(reason)
        unittest.TextTestRunner().run(unittest.TestSuite([skipped]))
        raise SystemExit(0)
    executable = str(python())
    os.execv(executable, [executable, *sys.argv])
