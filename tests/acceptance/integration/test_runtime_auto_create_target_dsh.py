"""runtime-auto-create AC-1..AC-4 on the target DSH: a new watt-code session gets a runtime without the panel."""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f1_env  # noqa: E402

HELPER = HELPERS / "rac-target-dsh.mts"


def run(name: str) -> dict:
    return f1_env.run_scenario(name, helper_source=HELPER, timeout=180)


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac1NewSession(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac1")

    def test_a_new_watt_code_session_has_one_selected_in_use_runtime_within_15_s(self):
        self.assertIsNotNone(self.r["elapsed"])
        self.assertLess(self.r["elapsed"], 15000)
        self.assertEqual(self.r["fresh"], ["in-use"])
        self.assertTrue(self.r["freshBound"])

    def test_other_preset_and_child_sessions_get_none(self):
        self.assertEqual((self.r["plain"], self.r["plainBinding"]), (0, False))
        self.assertEqual((self.r["child"], self.r["childBinding"]), (0, False))

    def test_two_concurrent_triggers_create_one(self):
        self.assertEqual(self.r["twice"], ["in-use"])
        self.assertEqual(self.r["total"], 2)


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac2NoAutomaticRuntime(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac2")

    def test_the_old_session_really_had_a_turn(self):
        self.assertTrue(self.r["oldHadTurn"])

    def test_stopped_crashed_and_old_sessions_get_no_new_runtime_after_a_restart(self):
        self.assertEqual(self.r["after"], self.r["before"])
        self.assertEqual(
            self.r["bound"],
            {"rac-ac2-stopped": None, "rac-ac2-crashed": None, "rac-ac2-old": None},
        )
        self.assertEqual({item["state"] for item in self.r["after"]}, {"dead"})


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac3FirstMessageWaits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac3")

    def test_the_first_step_starts_after_the_selection(self):
        self.assertGreaterEqual(self.r["firstRequestAfterMs"], 2500)
        self.assertTrue(self.r["firstRequestHasNotice"])
        self.assertGreaterEqual(self.r["noticeIndex"], 0)
        self.assertTrue(self.r["bound"])

    def test_execute_code_ran_in_the_automatic_runtime(self):
        self.assertIn("1", self.r["firstResult"])
        self.assertNotIn("no runtime", self.r["firstResult"].lower())


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac4FailureAndRace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.failed = run("ac4-fail")
        cls.race = run("ac4-race")

    def test_a_failed_create_is_not_retried_and_leaves_no_selection(self):
        self.assertEqual(len(self.failed["afterFail"]), 1)
        self.assertEqual(self.failed["afterFail"][0]["state"], "dead")
        self.assertEqual(self.failed["later"], self.failed["afterFail"])
        self.assertIsNone(self.failed["bound"])
        self.assertEqual(self.failed["noSelection"]["kind"], "no_selection")

    def test_manual_create_and_select_then_work(self):
        self.assertTrue(self.failed["manualBound"])
        self.assertEqual(self.failed["ran"], {"outcome": "ok", "text": "🔵 [INFO] 2"})

    def test_a_user_selection_made_first_wins_and_the_automatic_one_stays_new(self):
        self.assertEqual(self.race["bound"], self.race["mine"])
        self.assertEqual(self.race["mineState"], "in-use")
        self.assertEqual(self.race["others"], [{"sessionId": None, "state": "new"}])


if __name__ == "__main__":
    unittest.main()
