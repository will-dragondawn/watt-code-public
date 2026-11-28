"""F2.5 AC-1/AC-5 unit on a real runtime process.

A job outlives its cell; an explicit stop (SIGTERM) ends it with the runtime;
command output never reaches runtime.jsonl, only commands.log.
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
        if path.exists() and path.read_text().strip():
            return int(path.read_text().strip())
        time.sleep(0.02)
    raise AssertionError(f"{path} never got a pid")


class F25Ac1RuntimeUnit(protocol.RuntimeCase):
    def test_a_job_outlives_its_cell_and_ends_with_the_runtime(self):
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        client = self.handshaken()
        code = (
            f"job = sh_bg('echo $$ > {work}/bash.pid; sleep 600 & echo $! > {work}/child.pid; wait', purpose='t')\n"
            "sh('echo f25-sync-secret')"
        )
        reply = client.request(
            "execute", executionId=protocol.execution_id(), code=code
        )
        self.assertEqual(reply["result"]["outcome"], {"kind": "ok"})
        pids = [read_pid(work / "bash.pid"), read_pid(work / "child.pid")]
        self.assertTrue(all(alive(pid) for pid in pids))
        os.kill(self.runtime.process.pid, signal.SIGTERM)
        self.assertEqual(self.runtime.process.wait(timeout=5), 0)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and any(alive(pid) for pid in pids):
            time.sleep(0.02)
        self.assertEqual([alive(pid) for pid in pids], [False, False])
        journal = (self.runtime.log_dir / "runtime.jsonl").read_text()
        self.assertNotIn("f25-sync-secret", journal)
        commands = (self.runtime.log_dir / "commands.log").read_text()
        self.assertIn("out| f25-sync-secret", commands)


if __name__ == "__main__":
    unittest.main()
