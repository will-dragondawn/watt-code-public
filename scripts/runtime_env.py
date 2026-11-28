#!/usr/bin/env python3
"""Build the runtime's Python environment from the lock file and print its Python.

    python3 scripts/runtime_env.py <base python> [--test-service | --semantic-service]

The environment is a uv venv on the given interpreter with exactly the packages
of packages/runtime/requirements.lock (hashes required). It lives at
~/.cache/watt-code/runtime-env/<sha256 of the lock file>, so a changed lock gets
a new environment and an unchanged one is reused as it is.

`--test-service` builds the environment of tests/support/mock_service.py
instead, from tests/support/requirements.lock: the official MCP SDK lives
there and never in the runtime's environment. `--semantic-service` builds the
environment of packages/semantic-service from its own lock file.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "packages" / "runtime" / "requirements.lock"
TEST_SERVICE_LOCK = ROOT / "tests" / "support" / "requirements.lock"
SEMANTIC_SERVICE_LOCK = ROOT / "packages" / "semantic-service" / "requirements.lock"
OTHER_LOCKS = {
    "--test-service": TEST_SERVICE_LOCK,
    "--semantic-service": SEMANTIC_SERVICE_LOCK,
}
CACHE = Path.home() / ".cache" / "watt-code"


def ensure(base_python: str, lock: Path = LOCK) -> Path:
    """The environment's Python, building the environment first when it is missing."""
    digest = hashlib.sha256(lock.read_bytes()).hexdigest()
    environment = CACHE / "runtime-env" / digest
    python = environment / "bin" / "python"
    ready = environment / ".installed"
    if ready.is_file() and python.exists():
        return python
    # One builder at a time: a second `uv venv --clear` would wipe the environment
    # the first is installing into. The lock is beside the environment, which
    # --clear empties.
    environment.parent.mkdir(parents=True, exist_ok=True)
    with open(environment.parent / f"{digest}.lock", "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        if ready.is_file() and python.exists():
            return python
        env = {**os.environ, "UV_CACHE_DIR": str(CACHE / "uv-cache")}
        subprocess.run(
            [
                "uv",
                "venv",
                "--quiet",
                "--clear",
                "--python",
                base_python,
                str(environment),
            ],
            check=True,
            env=env,
            stdout=sys.stderr,
        )
        subprocess.run(
            ["uv", "pip", "install", "--quiet", "--python", str(python), "--require-hashes", "-r", str(lock)],
            check=True,
            env=env,
            stdout=sys.stderr,
        )  # fmt: skip
        ready.write_text("")
        return python


def main() -> int:
    options = sys.argv[2:]
    if (
        len(sys.argv) < 2
        or len(options) > 1
        or any(o not in OTHER_LOCKS for o in options)
    ):
        print(
            "usage: runtime_env.py <base python> [--test-service | --semantic-service]",
            file=sys.stderr,
        )
        return 2
    try:
        print(ensure(sys.argv[1], OTHER_LOCKS[options[0]] if options else LOCK))
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"runtime_env: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
