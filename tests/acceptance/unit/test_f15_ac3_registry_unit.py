"""AC-3 unit: the registry rejects duplicate bindings, unknown versions and unknown fields."""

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


def run_scenario(name: str) -> dict:
    completed = subprocess.run(
        ["node", str(HELPER), name],
        env={**os.environ, "F15_PLUGIN_ROOT": str(PLUGIN)},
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
    (PLUGIN / "dist" / "runtime-protocol.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class F15Ac3RegistryUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run_scenario("registry")

    def test_valid_registry_round_trips(self):
        self.assertTrue(self.result["accepted"])

    def test_duplicate_binding_is_rejected(self):
        self.assertIn(
            "more than one session", self.result["failures"]["duplicateBinding"]
        )

    def test_unknown_version_and_fields_are_rejected(self):
        self.assertIn("unsupported version", self.result["failures"]["unknownVersion"])
        self.assertIn("unknown field", self.result["failures"]["unknownField"])

    def test_notice_render_is_bounded_and_round_trips(self):
        notice = run_scenario("notice")
        self.assertLessEqual(notice["bytes"], 1024)
        self.assertTrue(notice["header"])
        self.assertEqual(notice["source"], "watt-code-runtime-notice-v2")
        self.assertEqual(
            notice["roundTrip"], "rn1_12345678-1234-4123-8123-123456789abc"
        )
        self.assertTrue(notice["rejectsUnknown"])


if __name__ == "__main__":
    sys.exit(unittest.main())
