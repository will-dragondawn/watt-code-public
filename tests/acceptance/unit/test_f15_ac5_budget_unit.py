"""AC-5 unit: finalizeContent enforces one 2048-byte total over output and errors.

Since the file-tools output fix the host fills the limit and cuts where it
falls; the line saying so is system text outside the count.
"""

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
    (PLUGIN / "dist" / "finalize.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class F15Ac5BudgetUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run_scenario("finalize")

    def test_total_never_exceeds_2048_utf8_bytes(self):
        self.assertLessEqual(self.result["internalBytes"], 2048)
        self.assertLessEqual(self.result["completeBytes"], 2048)

    def test_content_fills_the_limit_and_one_line_says_what_is_shown(self):
        # 1200 + 1 + 2400 + 1 + 50 = 3652 bytes; 2048 falls inside a 3-byte character.
        self.assertEqual(
            self.result["ok"],
            "A" * 1200
            + "\n"
            + "中" * 282
            + "\n[truncated by execute_code: 2047 of 3652 bytes]",
        )

    def test_internal_error_uses_the_ref_and_rejects_a_mismatched_identity(self):
        self.assertIn(
            "ref: 12345678/ex1_87654321-4321-4123-8123-123456789abc",
            self.result["internal"],
        )
        self.assertIn("before", self.result["internal"])
        self.assertNotIn("12345678/", self.result["wrongIdentity"])

    def test_malformed_results_fall_back_to_a_fixed_template(self):
        self.assertNotIn("nope", self.result["malformed"])
        self.assertIn("runtime log", self.result["malformed"])


if __name__ == "__main__":
    sys.exit(unittest.main())
