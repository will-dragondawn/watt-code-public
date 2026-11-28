"""Shared plumbing for F1.5 target-DSH integration tests.

Runtime sockets use the fixed /opt/wc root, so the test home and code
directory are ordinary temp directories. The helper runs one
scenario under tsx from a temp directory whose node_modules symlink every target
workspace package. Target tests skip unless WATT_CODE_TARGET_DSH names the
recorded checkout.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HELPER = Path(__file__).resolve().parent / "f15-target-dsh.mts"
HOST_ARTIFACT = ROOT / "packages" / "dsh-plugin" / "dist" / "host.js"
PRESET_ARTIFACT = ROOT / "packages" / "dsh-plugin" / "dist" / "index.js"
BUILD_SCRIPT = ROOT / "scripts" / "build.py"
OLD_DSH_HOME = Path.home() / ".dsh"
PINNED_PYTHON = Path(
    os.environ.get(
        "WATT_CODE_TEST_PYTHON", "/opt/homebrew/opt/python@3.14/bin/python3.14"
    )
)


def target_root() -> Path | None:
    value = os.environ.get("WATT_CODE_TARGET_DSH")
    return Path(value).resolve() if value else None


def skip_reason() -> "str | None":
    if target_root() is None:
        return "WATT_CODE_TARGET_DSH is not set"
    if not OLD_DSH_HOME.is_dir():
        return f"old DSH home {OLD_DSH_HOME} is missing"
    if not PINNED_PYTHON.is_file():
        return f"pinned Python {PINNED_PYTHON} is missing"
    if not HOST_ARTIFACT.is_file() or not PRESET_ARTIFACT.is_file():
        return "plugin artifacts are missing; run scripts/build.py"
    return None


def _link_target_modules(target: Path, destination: Path) -> None:
    modules = destination / "node_modules"
    modules.mkdir()
    packages: list[tuple[str, Path]] = []
    for package_json in sorted((target / "packages").rglob("package.json")):
        if "node_modules" in package_json.parts or ".git" in package_json.parts:
            continue
        try:
            manifest = json.loads(package_json.read_text(encoding="utf-8"))
        except OSError, json.JSONDecodeError:
            continue
        name = manifest.get("name")
        if isinstance(name, str) and name:
            packages.append((name, package_json.parent.resolve()))
    for package_json in sorted((target / "vendor").glob("*/package.json")):
        try:
            manifest = json.loads(package_json.read_text(encoding="utf-8"))
        except OSError, json.JSONDecodeError:
            continue
        name = manifest.get("name")
        if isinstance(name, str) and name:
            packages.append((name, package_json.parent.resolve()))
    for name, path in packages:
        link = modules / name
        if link.exists():
            continue
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(path)
    tsx = target / "node_modules" / "tsx"
    if not tsx.exists():
        raise RuntimeError(f"target tsx is missing: {tsx}")
    (modules / "tsx").symlink_to(tsx.resolve())


def _stop_leftovers(home: Path) -> None:
    """Kill runtime processes that this scenario left detached, then remove their sockets.

    The home's relay socket too (service-relay), left by a helper killed before its host disposed.
    """
    digest = hashlib.sha256(os.path.realpath(str(home)).encode()).hexdigest()[:12]
    try:
        os.unlink(f"/opt/wc/relay-{digest}.sock")
    except FileNotFoundError:
        pass
    try:
        listing = subprocess.check_output(["ps", "-axo", "pid=,command="], text=True)
    except OSError:
        return
    for line in listing.splitlines():
        if "server.py --runtime-id" not in line:
            continue
        match = re.search(r"--log-dir (\S+)", line)
        if match is None:
            continue
        log_dir = os.path.realpath(match.group(1))
        home_dir = os.path.realpath(str(home))
        if log_dir != home_dir and not log_dir.startswith(home_dir + os.sep):
            continue
        pid_text, _, command = line.strip().partition(" ")
        socket = re.search(r"--socket (\S+)", command)
        try:
            os.killpg(os.getpgid(int(pid_text)), signal.SIGKILL)
        except ProcessLookupError, PermissionError:
            pass
        if socket is not None:
            try:
                os.unlink(socket.group(1))
            except FileNotFoundError:
                pass


def run_scenario(name: str, extra_env: "dict[str, str] | None" = None) -> dict:
    """Run one helper scenario and return its parsed JSON result."""
    reason = skip_reason()
    if reason is not None:
        raise RuntimeError(reason)
    target = target_root()
    assert target is not None
    workdir = Path(tempfile.mkdtemp(prefix="f15-int-"))
    home = Path(tempfile.mkdtemp(prefix="f15-home-"))
    cwd = Path(tempfile.mkdtemp(prefix="f15-cwd-"))
    try:
        _link_target_modules(target, workdir)
        helper = workdir / "f15-target-dsh.mts"
        shutil.copyfile(HELPER, helper)
        env = {
            **os.environ,
            "WATT_CODE_TARGET_DSH": str(target),
            "F15_HOST": str(HOST_ARTIFACT),
            "F15_PRESET": str(PRESET_ARTIFACT),
            "F15_PYTHON": str(PINNED_PYTHON),
            "F15_OLD_HOME": str(OLD_DSH_HOME),
            "F15_HOME": str(home),
            "F15_CWD": str(cwd),
            "DSH_HOME": str(home),
            **(extra_env or {}),
        }
        completed = subprocess.run(
            ["node", "--import", "tsx/esm", str(helper), name],
            cwd=workdir,
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        if completed.returncode != 0:
            raise AssertionError(
                f"f15 helper {name} failed (exit {completed.returncode}):\n"
                f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
            )
        return json.loads(completed.stdout.strip().splitlines()[-1])
    finally:
        _stop_leftovers(home)
        shutil.rmtree(workdir, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(cwd, ignore_errors=True)
