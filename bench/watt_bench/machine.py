"""Settings that differ between machines. All come from environment variables; see bench/README.md.

WATT_BENCH_HOME        bench data on this machine (runs, cache, providers.json); default ~/watt-bench
WATT_CODE_TARGET_DSH   the target DSH checkout, as for scripts/deploy.sh; required to start a run
WATT_BENCH_JUDGE_HOST  ssh host that judges with the official SWE-bench harness; unset = no judging
WATT_BENCH_JUDGE_ROOT  directory on that host, relative to its home; default swebench-eval
WATT_BENCH_SEMANTIC_DIR  directory with the semantic service's config.toml; required when the
                       watt-code contestant takes part
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HOME = Path(os.environ.get("WATT_BENCH_HOME") or "~/watt-bench").expanduser()
RUNS = HOME / "runs"
CACHE = HOME / "cache"
PROVIDERS = HOME / "providers.json"
JUDGE_HOST = os.environ.get("WATT_BENCH_JUDGE_HOST", "")
JUDGE_ROOT = os.environ.get("WATT_BENCH_JUDGE_ROOT") or "swebench-eval"
SEMANTIC_DIR = os.environ.get("WATT_BENCH_SEMANTIC_DIR", "")
# Where scripts/deploy.sh installs the runtime Python.
PYTHON_ROOT = Path.home() / ".cache" / "watt-code" / "python"


def target_dsh() -> Path:
    value = os.environ.get("WATT_CODE_TARGET_DSH", "")
    if not value:
        raise RuntimeError("set WATT_CODE_TARGET_DSH to the target DSH checkout")
    path = Path(value).expanduser()
    if not (path / "apps" / "cli" / "src" / "bin.ts").exists():
        raise RuntimeError(f"WATT_CODE_TARGET_DSH={value} is not a DSH checkout")
    return path


def runtime_python() -> str:
    """The runtime Python scripts/deploy.sh installs; found the same way."""
    return _environment_python()


def semantic_python() -> str:
    """The Python of the semantic service's own environment, on the same base Python."""
    return _environment_python("--semantic-service")


def _environment_python(*option: str) -> str:
    version = (REPO / "scripts" / "runtime-python-version").read_text().strip()
    try:
        found = subprocess.run(
            [
                "uv",
                "python",
                "find",
                "--managed-python",
                "--no-project",
                "--system",
                version,
            ],
            capture_output=True,
            text=True,
            env={**os.environ, "UV_PYTHON_INSTALL_DIR": str(PYTHON_ROOT)},
        )
    except OSError as error:
        raise RuntimeError(
            f"uv is required to find the runtime Python: {error}"
        ) from None
    if found.returncode != 0:
        raise RuntimeError(
            f"runtime Python {version} is not installed: run scripts/deploy.sh once"
        )
    # The same environment deploy.sh builds from the lock file on that Python.
    built = subprocess.run(
        [
            sys.executable,
            str(REPO / "scripts" / "runtime_env.py"),
            found.stdout.strip(),
            *option,
        ],
        capture_output=True,
        text=True,
    )
    if built.returncode != 0:
        raise RuntimeError(
            f"cannot build the Python environment: {built.stderr.strip()}"
        )
    return built.stdout.strip()
