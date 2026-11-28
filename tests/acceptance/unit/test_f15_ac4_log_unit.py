"""AC-4 unit: JSONL filtering, execution association and cursor rotation."""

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
    (PLUGIN / "dist" / "runtime-log.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class F15Ac4LogUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run_scenario("logs")

    def test_execution_filter_reads_both_files_without_mixing(self):
        self.assertEqual(self.result["e1"], ["old"])
        self.assertEqual(self.result["e2"], ["new", "boom"])

    def test_no_filter_shows_every_record_once_across_pages(self):
        # An empty filter is the panel's default view: runtime-level records and
        # every execution's output, paged without repeats (2 + 2 + 200 records).
        self.assertEqual(self.result["allFirst"], ["started", "old", "new", "boom"])
        self.assertGreater(self.result["allPages"], 1)
        self.assertEqual(self.result["allTotal"], 204)

    def test_launcher_log_is_separate(self):
        self.assertEqual(self.result["launcher"], ["launcher"])

    def test_a_record_longer_than_one_read_does_not_hide_later_records(self):
        self.assertEqual(self.result["longLine"], [["stdout", 8192], ["lifecycle", 5]])
        self.assertEqual(self.result["longLauncher"], [8192, 5])

    def test_launcher_pages_return_each_record_once(self):
        self.assertEqual(self.result["launcherPaged"], {"total": 300, "unique": 300})

    def test_stale_cursor_is_refused(self):
        self.assertTrue(self.result["page3Next"])
        self.assertIn("rotated", self.result["stale"])

    def test_ref_round_trip_and_rejection(self):
        ref = run_scenario("ref")
        self.assertEqual(
            ref["ref"], "12345678/ex1_87654321-4321-4123-8123-123456789abc"
        )
        self.assertEqual(ref["parsed"]["shortId"], "12345678")
        self.assertIsNotNone(ref["invalid"])


if __name__ == "__main__":
    sys.exit(unittest.main())
