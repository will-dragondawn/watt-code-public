"""AC-3: selection changes are announced; death is learned from the dropped connection."""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F15Ac3TargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.selection = f15_env.run_scenario("ac3-selection")
        cls.crash = f15_env.run_scenario("ac3-crash")
        cls.resume = f15_env.run_scenario("ac3-resume")
        cls.resume_busy = f15_env.run_scenario("ac3-resume-busy")

    def test_create_does_not_bind(self):
        self.assertEqual(self.selection["afterCreate"], {"state": "new"})
        self.assertEqual(self.selection["afterCreateRequests"], 0)

    def test_selected_notice_reaches_the_next_request_once(self):
        self.assertEqual(self.selection["selectedNoticeCount"], 1)
        self.assertEqual(self.selection["pendingAfterAck"], [])

    def test_switch_requires_confirmation_and_kills_the_old_instance(self):
        self.assertEqual(self.selection["confirmCode"], "CONFIRM_REQUIRED")
        self.assertEqual(self.selection["beforeSwitch"]["state"], "in-use")
        states = {
            entry["id"]: entry["state"] for entry in self.selection["afterSwitch"]
        }
        self.assertEqual(states[self.selection["afterSwitch"][0]["id"]], "dead")
        self.assertEqual(self.selection["deadSelectCode"], "NOT_NEW")

    def test_stop_clears_selection_and_queues_no_notice(self):
        # runtime-quick-bind R7: an explicit stop is not a model event, so only
        # the earlier selection notice stays queued.
        self.assertEqual(self.selection["afterStop"]["bound"], None)
        self.assertNotIn("stopped", self.selection["afterStop"]["pending"])

    def test_crash_is_detected_from_the_connection_and_not_rebuilt(self):
        # Cleared without any call after the crash: the dropped connection is the signal.
        self.assertNotIn("bound", self.crash["afterCrash"])
        self.assertIn("crashed", self.crash["afterCrash"]["pending"])
        self.assertEqual(self.crash["afterCrash"]["list"][0]["state"], "dead")
        self.assertFalse(self.crash["newIdentical"])
        # The replacement starts empty: the old variable is gone.
        self.assertIn("NameError", self.crash["replacementResults"])

    def test_status_learned_busy_is_cleared_after_the_old_code_finishes(self):
        self.assertEqual(self.resume_busy["during"]["outcome"], {"kind": "busy"})
        self.assertEqual(self.resume_busy["after"]["outcome"], {"kind": "ok"})
        self.assertIsNone(self.resume_busy["switched"])
        entries = {entry["id"]: entry for entry in self.resume_busy["list"]}
        self.assertEqual(entries[self.resume_busy["runtimeId"]]["state"], "dead")
        self.assertEqual(entries[self.resume_busy["nextId"]]["state"], "in-use")

    def test_resume_keeps_live_binding_and_clears_dead_binding(self):
        self.assertEqual(
            self.resume["liveState"]["bound"], self.resume["liveState"]["list"][0]["id"]
        )
        self.assertNotIn("bound", self.resume["deadState"])
        self.assertIn("crashed", self.resume["deadState"]["pending"])
        entries = {entry["id"]: entry for entry in self.resume["deadState"]["list"]}
        self.assertEqual(entries[self.resume["doomedId"]]["state"], "dead")


if __name__ == "__main__":
    unittest.main()
