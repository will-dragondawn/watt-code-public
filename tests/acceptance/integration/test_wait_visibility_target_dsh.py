"""AC-1/AC-6: compare native results, durable messages and the next model request."""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

sys.path.insert(0, str(Path(__file__).parent / "helpers"))
import f15_env  # noqa: E402


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class WaitVisibilityTargetDsh(unittest.TestCase):
    def test_ac1_ac6_wait_projection_preserves_results_and_messages(self):
        pair = f15_env.run_scenario("wait-visibility-projection")
        result = pair["enabled"]
        baseline = pair["disabled"]
        self.assertEqual(baseline["reasons"], [])
        self.assertEqual(result["originals"], baseline["originals"])
        self.assertTrue(result["wakeNotice"])
        self.assertTrue(baseline["wakeNotice"])
        self.assertEqual(result["persistedMessages"], baseline["persistedMessages"])
        self.assertEqual(result["nextRequest"], baseline["nextRequest"])
        self.assertEqual(
            result["reasons"],
            [{"reason": "same reason", "groupTree": "turn"}] * 2,
            result,
        )
        self.assertEqual(
            result["originals"][0],
            "No background job is running; continue the task or finish with complete or give_up.",
        )
        self.assertEqual(result["originals"][1:], ["same reason"])
