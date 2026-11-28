"""AC-1, AC-4 and AC-5: wait projection and the composer jobs state boundary."""

import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
HELPER = Path(__file__).parent / "helpers" / "wait_visibility.mjs"


@unittest.skipUnless(
    (ROOT / "packages/dsh-plugin/dist/wait-definition.js").is_file(),
    "run scripts/build.py first",
)
class WaitVisibilityTest(unittest.TestCase):
    def run_case(self, name):
        result = subprocess.run(
            ["node", str(HELPER), name], capture_output=True, text=True, timeout=15
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_ac1_only_settled_readable_non_denied_wait_projects_the_original_reason(
        self,
    ):
        self.run_case("intent")

    def test_ac4_ac5_latest_current_binding_controls_list_and_stop(self):
        self.run_case("jobs")

    def test_ac4_stop_targets_one_job_and_does_not_repeat(self):
        self.run_case("stopOne")

    def test_ac5_slow_polls_settle_and_failed_reads_recover_without_events(self):
        self.run_case("retryReads")
