"""F2 AC-4 unit: an explicit stop (SIGTERM to the runtime) also ends running sh commands.

sh commands run in their own process groups, so the host's group SIGKILL alone
would leave them behind; the runtime kills them on SIGTERM before exiting.
"""

import os
import shutil
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path

PARALLEL = True

PROTOCOL_TESTS = (
    Path(__file__).resolve().parents[3]
    / "packages"
    / "runtime"
    / "tests"
    / "development"
    / "unit"
)
sys.path.insert(0, str(PROTOCOL_TESTS))
import test_server_protocol as protocol  # noqa: E402


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def read_pid(path: Path) -> int:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        text = path.read_text().strip() if path.exists() else ""
        if text:
            return int(text)
        time.sleep(0.02)
    raise AssertionError(f"{path} never got a pid")


class F2Ac4StopUnit(protocol.RuntimeCase):
    def test_sigterm_kills_running_sh_groups_then_exits(self):
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        client = self.handshaken()
        bash_pid, child_pid = work / "bash.pid", work / "child.pid"
        client.frame(
            "execute",
            executionId=protocol.execution_id(),
            code=f"sh('echo $$ > {bash_pid}; sleep 600 & echo $! > {child_pid}; wait')",
        )
        pids = [read_pid(bash_pid), read_pid(child_pid)]
        self.assertTrue(all(alive(pid) for pid in pids))
        os.kill(self.runtime.process.pid, signal.SIGTERM)
        self.assertEqual(self.runtime.process.wait(timeout=5), 0)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and any(alive(pid) for pid in pids):
            time.sleep(0.02)
        self.assertEqual([alive(pid) for pid in pids], [False, False])
        self.assertFalse(self.runtime.socket_path.exists())


if __name__ == "__main__":
    unittest.main()
