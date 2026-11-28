"""AC-1: a model error and a host restart keep the selected runtime and variables."""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F15Ac1TargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = f15_env.run_scenario("ac1-restart")

    def test_model_error_is_visible_without_internal_frames(self):
        text = self.result["errorResult"]
        self.assertIn("ZeroDivisionError", text)
        self.assertIn("<cell>", text)
        self.assertNotIn("Runtime internal error", text)

    def test_stdout_still_does_not_reach_the_model(self):
        self.assertIn("42", self.result["firstResult"])
        self.assertNotIn("not-model", self.result["firstResult"])

    def test_resume_keeps_the_same_selection_and_variables(self):
        self.assertIsNotNone(self.result["runtimeId"])
        self.assertEqual(self.result["runtimeId"], self.result["resumedRuntimeId"])
        self.assertIn("42", self.result["resumedResult"])
        entries = {entry["id"]: entry for entry in self.result["list"]}
        self.assertEqual(entries[self.result["runtimeId"]]["state"], "in-use")
        self.assertEqual(self.result["pending"], [])


if __name__ == "__main__":
    unittest.main()
