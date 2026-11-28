"""Freeze the plugin and runtime code a run uses (R6), and keep runs out of temp areas.

DSH's workspace-write sandbox lets agents write to platform temp areas, so a
run directory there would be writable from inside an attempt (sketch, first
experiments, item 3).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

PACKAGES = ("dsh-plugin", "dsh-preset-plugin", "runtime", "semantic-service")
# What decides how a run behaves; problem sets are pinned by their own hash.
CODE_PATHS = ("packages", "bench/watt_bench", "bench/contestants", "scripts")
_TEMP_ROOTS = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders")


class SnapshotError(RuntimeError):
    pass


def refuse_temp(path: Path) -> Path:
    """The resolved path, or SnapshotError when it lies in a temp area."""
    real = Path(os.path.realpath(path))
    roots = {*_TEMP_ROOTS, os.path.realpath(tempfile.gettempdir())}
    for root in roots:
        if real == Path(root) or Path(root) in real.parents:
            raise SnapshotError(
                f"{real} is in a temp area ({root}); agents can write there"
            )
    return real


def version(repo: Path) -> dict:
    """watt-code commit and whether the working tree has uncommitted changes."""

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
        ).stdout.strip()

    return {
        "watt_code_commit": git("rev-parse", "HEAD"),
        "dirty": git("status", "--porcelain", "--", *CODE_PATHS) != "",
    }


def take(repo: Path, dest: Path, target_dsh: Path) -> dict:
    """Build this checkout against the target DSH, then copy the run's packages into dest."""
    built = subprocess.run(
        ["python3", str(repo / "scripts" / "build.py")],
        env={**os.environ, "WATT_CODE_TARGET_DSH": str(target_dsh)},
        capture_output=True,
        text=True,
    )
    if built.returncode != 0:
        raise SnapshotError(
            f"build failed:\n{built.stdout[-2000:]}{built.stderr[-2000:]}"
        )
    for package in PACKAGES:
        shutil.copytree(
            repo / "packages" / package,
            dest / "packages" / package,
            symlinks=True,
            ignore=shutil.ignore_patterns(
                "__pycache__", "tests", ".pytest_cache", "baseline"
            ),
        )
    return version(repo)
