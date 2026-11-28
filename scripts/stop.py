"""Stop one deploy.sh instance and every runtime it created.

Usage: python3 scripts/stop.py [--keep-runtimes]
       WATT_CODE_DSH_HOME=<home> python3 scripts/stop.py [--keep-runtimes]   (if deploy.sh got one)

The DSH home is the same one deploy.sh used: WATT_CODE_DSH_HOME if set,
otherwise ~/.cache/watt-code/dsh-home/<worktree directory name>. DSH is stopped first so it cannot start new
runtimes; then every runtime in that home's registry that is not dead is
stopped the way the plugin stops one: the recorded process identity is
checked with identity.py, and only a matching process group is killed. A bare
PID is never trusted. The registry is left as is; the next DSH start on this
home sweeps the stopped runtimes to dead, which is why a stop through this
script reads as a crash to the next session.

`--keep-runtimes` leaves them running instead: they are detached processes, so
the next deploy on this home reuses them with their variables intact.

Exit codes: 0 = everything stopped, 1 = something could not be stopped
(listed on stderr, handle it by hand).
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IDENTITY = ROOT / "packages" / "dsh-plugin" / "identity.py"
SOCKET_ROOT = Path("/opt/wc")
DSH_ENTRY = "apps/cli/src/bin.ts"
DSH_GRACE_S = 10.0
RUNTIME_GRACE_S = 2.0
RUNTIME_TERM_S = 1.0  # time for a runtime to end its sh commands on SIGTERM


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stop_dsh(home: Path) -> str | None:
    """Stop the DSH process recorded in the pidfile; return a problem or None."""
    pidfile = home / "dsh.pid"
    if not pidfile.exists():
        print("stop: no DSH pidfile; DSH is not running from this home")
        return None
    pid = int(pidfile.read_text().strip())
    command = subprocess.run(
        ["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True
    ).stdout
    if DSH_ENTRY not in command:
        # Stale pidfile (deploy.sh was killed hard) and the PID may belong to someone else now.
        pidfile.unlink()
        print(f"stop: pidfile pid {pid} is not DSH; removed the stale pidfile")
        return None
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + DSH_GRACE_S
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    if alive(pid):
        os.kill(pid, signal.SIGKILL)
        time.sleep(0.5)
    if alive(pid):
        return f"DSH pid {pid} is still running"
    pidfile.unlink(missing_ok=True)
    print(f"stop: DSH pid {pid} stopped")
    return None


def load_runtimes(home: Path) -> dict[str, dict]:
    for path in (
        home / "storages" / "watt_code_runtime.json",
        home / "storages" / "watt_code_runtime" / "global.json",
    ):
        if path.exists():
            document = json.loads(path.read_text())
            registry = document.get("global") or {}
            return registry.get("runtimes") or {}
    return {}


def lookup(pid: int) -> tuple[str, dict | None]:
    result = subprocess.run(
        [sys.executable, str(IDENTITY), "--pid", str(pid)],
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        return "found", json.loads(result.stdout)
    if result.returncode == 3:
        return "gone", None
    return "failed", None


def same(found: dict, recorded: dict) -> bool:
    return all(
        found.get(key) == recorded.get(key)
        for key in ("pid", "uid", "startSec", "startUsec")
    )


def stop_runtime(runtime_id: str, record: dict) -> str | None:
    """Stop one runtime; return a problem or None."""
    recorded = record.get("process")
    if recorded is None:
        return f"runtime {runtime_id}: no recorded identity"
    pid = recorded["pid"]
    kind, found = lookup(pid)
    if kind == "failed":
        return f"runtime {runtime_id}: identity of pid {pid} cannot be queried"
    if kind == "found" and same(found, recorded):
        # SIGTERM first: the runtime then kills its sh commands, which run in
        # their own process groups; the group SIGKILL follows for the rest.
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        term_deadline = time.monotonic() + RUNTIME_TERM_S
        while time.monotonic() < term_deadline and lookup(pid)[0] == "found":
            time.sleep(0.05)
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + RUNTIME_GRACE_S
        while True:
            kind, found = lookup(pid)
            if kind == "gone" or (kind == "found" and not same(found, recorded)):
                break
            if time.monotonic() >= deadline:
                return f"runtime {runtime_id}: pid {pid} is still running"
            time.sleep(0.1)
        print(f"stop: runtime {runtime_id} (pid {pid}) stopped")
    else:
        print(f"stop: runtime {runtime_id} was already gone")
    socket = SOCKET_ROOT / f"{runtime_id}.sock"
    if socket.is_socket() and not socket.is_symlink():
        socket.unlink()
    return None


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    unknown = [argument for argument in argv if argument != "--keep-runtimes"]
    if unknown:
        print(f"stop: unknown argument {unknown[0]!r}; usage: stop.py [--keep-runtimes]", file=sys.stderr)
        return 2
    keep_runtimes = "--keep-runtimes" in argv
    # Same default as deploy.sh: one home per worktree (= seat) name.
    home = Path(
        os.environ.get("WATT_CODE_DSH_HOME")
        or Path.home() / ".cache" / "watt-code" / "dsh-home" / ROOT.name
    )
    if not home.is_dir():
        print(f"stop: DSH home {home} does not exist", file=sys.stderr)
        return 1
    problems = [problem for problem in [stop_dsh(home)] if problem]
    if not problems and keep_runtimes:
        live = [runtime_id for runtime_id, record in load_runtimes(home).items() if record.get("state") != "dead"]
        if live:
            print(f"stop: keeping {len(live)} runtime(s); the next deploy reuses them")
    elif not problems:
        for runtime_id, record in load_runtimes(home).items():
            if record.get("state") != "dead":
                problem = stop_runtime(runtime_id, record)
                if problem:
                    problems.append(problem)
    for problem in problems:
        print(f"stop: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
