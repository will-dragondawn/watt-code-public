"""AC-2: cancel keeps state; a non-cooperative loop reports busy without a queue."""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F15Ac2TargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = f15_env.run_scenario("ac2-cancel")

    def test_cooperative_cancel_keeps_variables(self):
        self.assertEqual(self.result["afterCooperative"]["outcome"], {"kind": "ok"})
        self.assertIn("7", self.result["afterCooperative"]["outputs"][0]["text"])

    def test_stubborn_loop_makes_the_next_call_busy_immediately(self):
        self.assertEqual(self.result["afterStubborn"]["outcome"], {"kind": "busy"})
        self.assertLess(self.result["stubbornMs"], 1000)


if __name__ == "__main__":
    unittest.main()
