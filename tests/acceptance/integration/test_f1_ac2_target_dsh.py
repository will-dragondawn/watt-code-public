"""AC-2 target-DSH: the graph runs on explicit end tools.

A plain assistant message steers the same turn; a later execute_code shows state
kept across calls; complete ends the turn with no further model request. A
give_up branch stops too, and the following turn starts fresh (the conclusion is
not inherited).
"""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f1_env  # noqa: E402


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class F1Ac2TargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.complete = f1_env.run_scenario("ac2-complete")
        cls.giveup = f1_env.run_scenario("ac2-giveup")
        cls.cwd = f1_env.run_scenario("ac2-cwd")

    def test_plain_message_steers_the_same_turn(self):
        self.assertEqual(
            self.complete["steerText"],
            ["Continue using execute_code, or finish with complete or give_up."],
        )
        self.assertTrue(self.complete["steeredRequestHasSteer"])

    def test_state_persists_across_executions(self):
        self.assertEqual(self.complete["stateResult"], "🔵 [INFO] 42")

    def test_complete_ends_without_a_further_request(self):
        self.assertEqual(self.complete["requests"], 4)
        self.assertEqual(self.complete["turnEnds"], [{"kind": "completed"}])

    def test_give_up_stops_the_first_turn(self):
        self.assertEqual(self.giveup["firstTurnRequests"], 1)
        self.assertEqual(self.giveup["firstTurnEnds"], [{"kind": "completed"}])

    def test_relative_paths_use_the_session_working_directory(self):
        # The host process runs in the temp workdir with its own probe.txt; the
        # session cwd holds a different probe.txt, which execute_code must read.
        self.assertEqual(self.cwd["hostProbe"], "host-cwd")
        self.assertEqual(self.cwd["toolResult"], "🔵 [INFO] session-cwd")

    def test_next_turn_does_not_inherit_the_conclusion(self):
        self.assertTrue(self.giveup["secondTurnSteered"])
        self.assertEqual(self.giveup["requests"], 3)
        self.assertEqual(
            self.giveup["turnEnds"], [{"kind": "completed"}, {"kind": "completed"}]
        )


if __name__ == "__main__":
    unittest.main()
