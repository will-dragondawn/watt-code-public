"""AC-4: internal failures carry a ref; the panel resolves it and no secret reaches the model."""

import re
import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402

INTERNAL_PROMPT = re.compile(
    r"Runtime internal error \(ref: [0-9a-f]{8}/ex1_[0-9a-f-]+\)"
)


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F15Ac4TargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = f15_env.run_scenario("ac4-errors")

    def test_model_gets_the_fixed_ref_prompt_only(self):
        self.assertRegex(self.result["tool"], INTERNAL_PROMPT)
        self.assertIn("give_up", self.result["tool"])
        self.assertNotIn("SECRET_MARKER", self.result["tool"])
        self.assertNotIn("SECRET_STDOUT", self.result["tool"])

    def test_ref_locates_the_full_internal_traceback_and_stdout(self):
        self.assertIsNotNone(self.result["ref"])
        self.assertTrue(self.result["loggedHasTraceback"])
        self.assertTrue(self.result["loggedHasSecret"])
        self.assertIn("internal_error", self.result["loggedKinds"])
        self.assertIn("stdout", self.result["loggedKinds"])

    def test_no_stdout_or_internal_text_enters_the_model(self):
        self.assertFalse(self.result["modelHasSecret"])
        self.assertLessEqual(self.result["toolLength"], 2048)


if __name__ == "__main__":
    unittest.main()
