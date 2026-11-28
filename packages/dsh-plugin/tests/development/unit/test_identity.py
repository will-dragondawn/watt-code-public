"""Process identity helper: self lookup, absent pid, and the exact record fields."""

import json
import os
import subprocess
import sys
import unittest

PARALLEL = True

ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)
HELPER = os.path.join(ROOT, "identity.py")
PYTHON = os.environ.get(
    "WATT_CODE_TEST_PYTHON", "/opt/homebrew/opt/python@3.14/bin/python3.14"
)


@unittest.skipUnless(sys.platform == "darwin", "libproc identity is macOS-only")
class ProcessIdentityUnit(unittest.TestCase):
    def run_helper(self, pid: int):
        completed = subprocess.run(
            [PYTHON, HELPER, "--pid", str(pid)],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return completed, json.loads(completed.stdout.strip().splitlines()[-1])

    def test_self_identity_is_stable_and_fully_typed(self):
        first, value = self.run_helper(os.getpid())
        second, again = self.run_helper(os.getpid())
        self.assertEqual(first.returncode, 0)
        self.assertEqual(value["pid"], os.getpid())
        self.assertEqual(value["uid"], os.getuid())
        self.assertIsInstance(value["startSec"], str)
        self.assertIsInstance(value["startUsec"], int)
        self.assertEqual(value, again)
        self.assertEqual(second.returncode, 0)

    def test_absent_pid_exits_three(self):
        completed, value = self.run_helper(999_999)
        self.assertEqual(completed.returncode, 3)
        self.assertEqual(value, {"error": "not-found"})


if __name__ == "__main__":
    unittest.main()
