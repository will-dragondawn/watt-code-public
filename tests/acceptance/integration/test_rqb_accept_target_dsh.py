"""runtime-quick-bind acceptance evidence: what the model reads, and a batch.

AC-6: the sentences the model actually receives around a first bind, a failed
retry, a crash and the rebind after it, counted per request.
AC-3: the batch binds row by row (unit), each bound row executes in its own
directory (two harness runs), and a failing row's reason stays its own.
"""

import json
import os
import sys
import unittest
from pathlib import Path

SERIAL_REASON = (
    "target-DSH integration boots several harnesses and real runtimes; serial "
    "keeps storage, processes and the fixed socket root bounded"
)
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402

SELECTED = "A new runtime was selected; its variables start empty. Code files are not affected."
CRASHED = "The previous runtime died and the selection was cleared. Code files are not affected."
SWITCHED = "Switched to a new runtime; all old variables are discarded. Code files are not affected."


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class RuntimeQuickBindAcceptanceEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f15_env.run_scenario("rqb-accept")

    def test_the_model_reads_one_first_bind_sentence_and_nothing_more_after_a_failed_retry(self):
        """AC-6: the first binding names no previous runtime; a lost CAS notifies nobody."""
        self.assertEqual(self.r["selectedCount"], 1)
        self.assertEqual(self.r["selected"], [SELECTED])
        self.assertEqual(self.r["retryCode"], "SELECTION_CHANGED")
        self.assertEqual(self.r["afterRetryCount"], 2)
        self.assertEqual(self.r["afterRetry"], [SELECTED, SWITCHED])

    def test_an_explicit_stop_says_nothing_and_the_rebind_after_it_warns_once(self):
        """AC-6: stop -> send -> rebind -> send, on the same request chain."""
        self.assertEqual(self.r["afterStopCount"], 1)
        self.assertEqual(self.r["afterStopRebindCount"], 2)
        self.assertEqual(self.r["afterStopRebind"][-1], SWITCHED)

    def test_a_crash_reports_the_failure_without_a_variable_claim(self):
        """AC-6: the crash adds exactly one sentence, and it says nothing about variables."""
        self.assertEqual(self.r["afterCrashCount"], 3)
        self.assertIn(CRASHED, self.r["afterCrash"])
        self.assertNotIn("variables", CRASHED)
        self.assertNotIn("lost", CRASHED.lower())

    def test_the_rebind_after_a_crash_carries_the_one_discard_reminder(self):
        """AC-6: the reminder arrives with the successful rebind, once."""
        self.assertEqual(self.r["afterCrashRebindCount"], 4)
        self.assertEqual(self.r["afterCrashRebind"][-1], SWITCHED)

    def test_two_bound_rows_run_in_their_own_directories(self):
        """AC-3: each row's runtime executes in that session's directory."""
        outcome = f15_env.run_scenario("rqb-batch-cwd")
        # The whole reported path, not a prefix: a runtime started in a
        # subdirectory of the session's directory must fail this.
        def reported(entry: dict) -> str:
            lines = [line.strip() for line in entry["cwd"].splitlines() if line.strip()]
            return lines[-1].replace("🔵 [INFO] ", "")

        self.assertEqual(os.path.realpath(reported(outcome["first"])), os.path.realpath(outcome["dirA"]))
        self.assertEqual(os.path.realpath(reported(outcome["second"])), os.path.realpath(outcome["dirB"]))

    def test_a_read_only_cold_session_is_refused(self):
        """AC-3: a stored log that says read-only never starts a writable runtime."""
        self.assertIn("read-only", self.r["readonlyCold"])
        self.assertNotEqual(self.r["readonlyCold"], "created")

    def test_a_mode_event_without_a_value_is_not_the_no_event_case(self):
        """AC-3: an event that exists but states no mode refuses; only "no event" takes the default."""
        self.assertIn("unknown session", self.r["valuelessCold"])
        self.assertEqual(self.r["noEventCold"], "created")

    def test_a_cold_session_whose_log_cannot_be_read_is_refused(self):
        """AC-3: an unreadable log is not "no mode": the deployment default must not stand in for it."""
        self.assertIn("unknown session", self.r["unreadableCold"])
        self.assertNotEqual(self.r["unreadableCold"], "created")


if __name__ == "__main__":
    sys.exit(unittest.main())
