"""AC-6 unit: a PID is only signalled while every recorded identity field matches."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
HELPER = Path(__file__).resolve().parent / "helpers" / "f15_unit.mjs"
PLUGIN = ROOT / "packages" / "dsh-plugin"
IDENTITY = ROOT / "packages" / "dsh-plugin" / "identity.py"
PYTHON = os.environ.get(
    "WATT_CODE_TEST_PYTHON", "/opt/homebrew/opt/python@3.14/bin/python3.14"
)


def run_scenario(name: str) -> dict:
    completed = subprocess.run(
        ["node", str(HELPER), name],
        env={
            **os.environ,
            "F15_PLUGIN_ROOT": str(PLUGIN),
            "F15_IDENTITY": str(IDENTITY),
            "F15_PYTHON": PYTHON,
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"f15 unit helper {name} failed:\n{completed.stdout}\n{completed.stderr}"
        )
    return json.loads(completed.stdout.strip().splitlines()[-1])


@unittest.skipUnless(
    (PLUGIN / "dist" / "process-identity.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
@unittest.skipUnless(Path(PYTHON).is_file(), f"pinned Python {PYTHON} is missing")
class F15Ac6IdentityUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run_scenario("identity")

    def test_mismatched_identity_never_gets_a_signal(self):
        self.assertFalse(self.result["mismatchKilled"])
        self.assertTrue(self.result["aliveAfterMismatch"])

    def test_matching_identity_is_signalled(self):
        self.assertTrue(self.result["matchedKilled"])
        self.assertFalse(self.result["aliveAfterMatch"])


if __name__ == "__main__":
    sys.exit(unittest.main())
