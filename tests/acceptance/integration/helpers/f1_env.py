"""Shared plumbing for F1 target-DSH integration tests.

Builds the plugin with the target's tsc, prepares a temp directory whose
node_modules symlink every target workspace package (so the helper's bare
imports resolve without touching the target checkout), copies the helper there,
and runs one scenario under tsx. Target-dsh tests are skipped unless
WATT_CODE_TARGET_DSH names the recorded checkout.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HELPER = Path(__file__).resolve().parent / "f1-target-dsh.mts"
ARTIFACT = ROOT / "packages" / "dsh-plugin" / "dist" / "index.js"
HOST_ARTIFACT = ROOT / "packages" / "dsh-plugin" / "dist" / "host.js"
BUILD_SCRIPT = ROOT / "scripts" / "build.py"
OLD_DSH_HOME = Path.home() / ".dsh"
# Version-pinned interpreter: the minor version is fixed in the path (no floating
# /opt/homebrew/bin/python3 link). WATT_CODE_TEST_PYTHON names another Python 3.14.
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
    return None


def _build_artifact(target: Path) -> None:
    if ARTIFACT.is_file():
        return
    env = {**os.environ, "WATT_CODE_TARGET_DSH": str(target)}
    subprocess.run([sys.executable, str(BUILD_SCRIPT)], check=True, env=env)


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

    A helper killed before its host disposed also leaves the home's relay
    socket (service-relay): /opt/wc/relay-<SHA-256 of the real home, 12 hex>.sock.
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


def run_scenario(
    name: str,
    extra_env: "dict[str, str] | None" = None,
    helper_source: Path = HELPER,
    timeout: int = 120,
) -> dict:
    """Run one scenario of a helper (the F1 one by default) and return its parsed JSON result."""
    reason = skip_reason()
    if reason is not None:
        raise RuntimeError(reason)
    target = target_root()
    assert target is not None
    _build_artifact(target)
    workdir = Path(tempfile.mkdtemp(prefix="f1-int-"))
    try:
        _link_target_modules(target, workdir)
        helper = workdir / helper_source.name
        shutil.copyfile(helper_source, helper)
        home = Path(tempfile.mkdtemp(prefix="f1-home-"))
        (workdir / "probe.txt").write_text("host-cwd", encoding="utf-8")
        env = {
            **os.environ,
            "WATT_CODE_TARGET_DSH": str(target),
            "F1_ARTIFACT": str(ARTIFACT),
            "F1_PYTHON": str(PINNED_PYTHON),
            "F1_OLD_HOME": str(OLD_DSH_HOME),
            "F1_HOST": str(HOST_ARTIFACT),
            "DSH_HOME": str(home),
            **(extra_env or {}),
        }
        completed = subprocess.run(
            ["node", "--import", "tsx/esm", str(helper), name],
            cwd=workdir,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if completed.returncode != 0:
            raise AssertionError(
                f"helper {helper_source.name} {name} failed (exit {completed.returncode}):\n"
                f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
            )
        return json.loads(completed.stdout.strip().splitlines()[-1])
    finally:
        _stop_leftovers(home)
        shutil.rmtree(workdir, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)
