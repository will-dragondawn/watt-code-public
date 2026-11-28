"""Start and stop a target DSH in service mode and call its /api (R7, R10, R11, R13).

Interface as verified in the sketch's first experiments: GET /connect with the
launch token gives an API cookie; unary calls are POST /api/<namespace>/<method>.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import signal
import subprocess
import time
import urllib.parse
import uuid
from pathlib import Path

PROFILE = "bench"
URL_PATTERN = re.compile(r"http://127\.0\.0\.1:\d+/\?token=[\w-]+")
GOAL_OBJECTIVE = "Finish the task given in the first user message of this session."


class DshError(RuntimeError):
    pass


class Dsh:
    def __init__(self, process: subprocess.Popen, url: str, home: Path) -> None:
        self.process = process
        self.home = home
        parsed = urllib.parse.urlparse(url)
        self.host, self.port = parsed.hostname, parsed.port
        token = urllib.parse.parse_qs(parsed.query)["token"][0]
        connection = http.client.HTTPConnection(self.host, self.port, timeout=30)
        connection.request("GET", f"/connect?token={token}&interactions=none")
        response = connection.getresponse()
        response.read()
        cookie = response.getheader("set-cookie")
        if response.status != 302 or not cookie:
            raise DshError(f"/connect answered {response.status}")
        self.cookie = cookie.split(";", 1)[0]

    @classmethod
    def start(
        cls, home: Path, target: Path, patch_text: str, log: Path, timeout: float = 180
    ) -> Dsh:
        """A fresh DSH_HOME seeded with the target's credentials; the profile comes from the shipped web template."""
        home.mkdir(parents=True, exist_ok=True)
        shutil.copy2(
            target / ".dsh-home" / ".credentials.yaml", home / ".credentials.yaml"
        )
        patch = home / "contestant.patch.yml"
        patch.write_text(patch_text, encoding="utf-8")
        env = {**os.environ, "DSH_HOME": str(home)}
        base = [
            "node",
            "--import",
            "tsx/esm",
            "apps/cli/src/bin.ts",
            "--profile",
            PROFILE,
            "--patch",
            str(patch),
        ]
        dumped = subprocess.run(
            [*base, "--from-default-profile", "web", "--dump-config"],
            cwd=target,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if dumped.returncode != 0:
            raise DshError(f"profile setup failed: {dumped.stderr[-1000:]}")
        (home / "effective-profile.yml").write_text(dumped.stdout, encoding="utf-8")
        # The log may hold earlier starts; only what this start writes counts.
        offset = log.stat().st_size if log.exists() else 0
        out = log.open("a", encoding="utf-8")
        process = subprocess.Popen(
            [*base, "--host", "127.0.0.1", "--port", "0", "--no-open"],
            cwd=target,
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        # scripts/stop.py stops the DSH named in this pidfile and every runtime of the home.
        (home / "dsh.pid").write_text(f"{process.pid}\n", encoding="utf-8")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with log.open("rb") as handle:
                handle.seek(offset)
                match = URL_PATTERN.search(handle.read().decode("utf-8", "replace"))
            if match:
                try:
                    return cls(process, match.group(0), home)
                except OSError, DshError:
                    # Up but not reachable: do not leave it running.
                    stop_group(process.pid)
                    raise
            if process.poll() is not None:
                raise DshError(
                    f"DSH exited {process.returncode} before printing its URL"
                )
            time.sleep(0.5)
        stop_group(process.pid)
        raise DshError("DSH did not print its URL in time")

    def call(self, endpoint: str, args: dict, timeout: float = 120) -> object:
        body = json.dumps(
            {
                "type": "client-request",
                "rpcId": str(uuid.uuid4()),
                "method": endpoint,
                "payload": {"args": args},
            }
        )
        connection = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        connection.request(
            "POST",
            f"/api/{endpoint}",
            body,
            {
                "content-type": "application/json",
                "cookie": self.cookie,
                "host": f"{self.host}:{self.port}",
            },
        )
        response = connection.getresponse()
        data = response.read()
        if response.status != 200:
            raise DshError(f"{endpoint}: HTTP {response.status}")
        result = json.loads(data)["result"]
        if not result.get("ok"):
            raise DshError(f"{endpoint}: {result.get('error')}")
        return result.get("value")

    # Sessions

    def create_session(self, cwd: Path, preset: str, model: str) -> str:
        session = self.call(
            "session/create", {"request": {"cwd": str(cwd), "agentPreset": preset}}
        )["sessionId"]
        provider, name = model.split("/", 1)
        self.call(
            "session/selectModel",
            {"request": {"sessionId": session, "provider": provider, "model": name}},
        )
        return session

    def prompt(self, session: str, text: str) -> None:
        self.call(
            "session/prompt",
            {
                "request": {
                    "requestId": str(uuid.uuid4()),
                    "sessionId": session,
                    "mode": "queue",
                    "content": [{"type": "text", "text": text}],
                }
            },
        )

    def cancel(self, session: str) -> None:
        self.call("session/cancel", {"request": {"sessionId": session}})

    def wait_idle(self, session: str, timeout_s: float) -> bool:
        value = self.call(
            "session/wait",
            {"request": {"sessionId": session, "timeoutMs": int(timeout_s * 1000)}},
            timeout=timeout_s + 30,
        )
        return value["reason"] == "idle"

    def manage(self, request: dict) -> object:
        reply = self.call("wattCodeRuntime/manage", {"request": request})
        if not reply.get("ok"):
            raise DshError(f"manage {request.get('method')}: {reply}")
        return reply.get("value")

    def create_goal(self, session: str) -> None:
        self.call(
            "goals/create",
            {"agentId": session, "request": {"objective": GOAL_OBJECTIVE}},
        )

    def clear_goal(self, session: str) -> None:
        goal = self.call("goals/get", {"agentId": session})
        if goal:
            self.call(
                "goals/clear",
                {
                    "agentId": session,
                    "ref": {"id": goal["id"], "revision": goal["revision"]},
                },
            )

    def session_log(self, session: str) -> Path | None:
        found = sorted(self.home.glob(f"sessions/*/{session}/session.v4.jsonl*"))
        return found[0] if found else None

    def child_logs(self, session: str) -> list[Path]:
        """Logs of sessions started under this one (subagents), at any depth."""
        from watt_bench.attempt import read_session

        parents: dict[str, tuple[str, Path]] = {}
        for path in self.home.glob("sessions/*/*/session.v4.jsonl*"):
            first = read_session(path).split(b"\n", 1)[0]
            try:
                # The v4 file header is flat: {"type": "session", "id", "parentSession", ...}.
                header = json.loads(first)
            except ValueError:
                continue
            if isinstance(header.get("parentSession"), str):
                parents[path.parent.name] = (header["parentSession"], path)
        found, frontier = [], {session}
        while frontier:
            frontier = {
                child for child, (parent, _) in parents.items() if parent in frontier
            }
            found.extend(parents[child][1] for child in sorted(frontier))
        return found

    def stop(self) -> None:
        """DSH and the runtimes it started (they outlive DSH), then whatever is left of its group."""
        stop_home(self.home)
        stop_group(self.process.pid)


STOP_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "stop.py"


def stop_home(home: Path) -> str:
    """scripts/stop.py for one DSH_HOME; its report, for the run log."""
    done = subprocess.run(
        ["python3", str(STOP_SCRIPT)],
        env={**os.environ, "WATT_CODE_DSH_HOME": str(home)},
        capture_output=True,
        text=True,
    )
    return (done.stdout + done.stderr).strip()


def group_belongs_to(pgid: int, marker: str) -> bool:
    """Whether some live process in this process group names marker (a run directory) on its command line,
    so a recorded group id that the system has since reused is never signalled."""
    listed = subprocess.run(
        ["ps", "-A", "-o", "pgid=,command="], capture_output=True, text=True
    ).stdout
    for line in listed.splitlines():
        group, _, command = line.strip().partition(" ")
        if group == str(pgid) and marker in command:
            return True
    return False


def stop_group(pid: int, grace: float = 10) -> None:
    """SIGTERM the process group, then SIGKILL what is left."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pid, sig)
        except ProcessLookupError, PermissionError:
            return
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            try:
                os.killpg(pid, 0)
            except ProcessLookupError, PermissionError:
                # EPERM: only processes we may not signal remain in the group (seen after DSH exits).
                return
            time.sleep(0.2)
