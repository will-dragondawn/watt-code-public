"""AC-6 unit: dead sweep clears selection, never guesses identities, and stops with the manager."""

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
    (PLUGIN / "dist" / "runtime-manager.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
@unittest.skipUnless(Path(PYTHON).is_file(), f"pinned Python {PYTHON} is missing")
class F15Ac6SweepUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run_scenario("sweep")

    def test_sweep_marks_dead_and_clears_bindings(self):
        runtimes = self.result["afterFirst"]["runtimes"]
        self.assertEqual(
            runtimes["rt1_11111111-1111-4111-8111-111111111111"]["state"], "dead"
        )
        self.assertEqual(
            runtimes["rt1_22222222-2222-4222-8222-222222222222"]["state"], "dead"
        )
        bindings = self.result["afterFirst"]["bindings"]
        self.assertIsNone(bindings["s1"]["runtimeId"])
        self.assertEqual(bindings["s1"]["pending"][-1]["reason"], "crashed")
        self.assertEqual(bindings["s2"]["pending"][-1]["reason"], "crashed")

    def test_dead_records_with_an_identity_are_retried_and_cleaned(self):
        self.assertIsNone(self.result["deadRetryProcess"])

    def test_selection_invalidation_is_published(self):
        self.assertIn("s1", self.result["events"])
        self.assertIn("s2", self.result["events"])

    def test_timer_runs_and_is_released_on_dispose(self):
        self.assertGreater(self.result["afterDispose"], self.result["beforeTimer"])
        self.assertEqual(self.result["afterDispose"], self.result["afterWait"])


if __name__ == "__main__":
    sys.exit(unittest.main())
