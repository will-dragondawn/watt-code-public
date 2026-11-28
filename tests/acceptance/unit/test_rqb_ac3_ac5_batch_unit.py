"""runtime-quick-bind AC-3/AC-5 unit: the batch binding, driven one session at a time.

AC-3: a row bound elsewhere since the panel loaded is skipped, not bound twice; a
failing row does not stop the others; the rows that succeed name different ids.
AC-5: a cancelled batch and a skipped row produce no bind at all.
"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
HELPER = Path(__file__).resolve().parent / "helpers" / "rqb_batch_bind_unit.mjs"
PLUGIN = ROOT / "packages" / "dsh-plugin"
DIST = PLUGIN / "dist"


def run_case(name: str) -> dict:
    completed = subprocess.run(
        ["node", "-e", f"import(process.argv[1]).then(m => m.{name}()).then(r => console.log(JSON.stringify(r)))", HELPER.as_uri()],
        env={**os.environ, "F15_PLUGIN_ROOT": str(PLUGIN)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    if completed.returncode != 0:
        raise AssertionError(completed.stdout + completed.stderr)
    return json.loads(completed.stdout.strip().splitlines()[-1])


@unittest.skipUnless(
    (DIST / "client" / "batch-bind.js").is_file(),
    "the client bundle is missing; run scripts/build.py",
)
class RuntimeQuickBindBatchUnit(unittest.TestCase):
    def test_a_row_bound_elsewhere_is_skipped_and_never_bound_again(self):
        """AC-3: the list is read again; a row with a binding is not bound twice."""
        outcome = run_case("skippedRow")
        self.assertEqual(outcome["results"]["s2"], "skipped: not bindable")
        self.assertNotIn("s2", outcome["bound"])
        self.assertEqual(outcome["bound"], ["s1"])

    def test_a_cancelled_batch_binds_nothing(self):
        """AC-5: cancelling is no call at all - no list read, no bind, no event."""
        outcome = run_case("cancelledBatch")
        self.assertEqual(outcome["calls"], 0)
        self.assertEqual(outcome["results"], {})

    def test_successful_rows_name_different_runtime_ids(self):
        """AC-3: two rows never report the same selection."""
        outcome = run_case("distinctIds")
        first, second = outcome["results"]["s1"], outcome["results"]["s2"]
        self.assertTrue(first.startswith("selected "))
        self.assertTrue(second.startswith("selected "))
        self.assertNotEqual(first, second)

    def test_a_failing_row_reports_its_own_reason_and_the_rest_continue(self):
        """AC-3: one row's failure neither stops nor renames the others."""
        outcome = run_case("failingRowDoesNotStopOthers")
        self.assertEqual(outcome["results"]["s1"].startswith("selected "), True)
        self.assertIn("read-only", outcome["results"]["s2"])
        self.assertEqual(outcome["results"]["s3"].startswith("selected "), True)
        self.assertEqual(outcome["bound"], ["s1", "s2", "s3"])

    def test_only_checked_rows_change_and_an_existing_result_is_kept(self):
        """AC-3: unchecked rows keep what they had; a bound row's id is not overwritten."""
        outcome = run_case("onlyCheckedRowsGetResults")
        self.assertEqual(set(outcome["results"].keys()), {"s1", "s2"})
        self.assertEqual(outcome["results"]["s2"], "selected 22222222")
        self.assertEqual(outcome["bound"], ["s1"])

    def test_an_unreadable_list_binds_nothing_and_keeps_the_error(self):
        """AC-3: "cannot ask" is not "nothing to bind"."""
        outcome = run_case("listFailureKeepsChecks")
        self.assertEqual(outcome["bound"], [])
        self.assertIn("BAD_REQUEST", outcome["listError"])
        self.assertEqual(outcome["results"], {})


if __name__ == "__main__":
    sys.exit(unittest.main())
