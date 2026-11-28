"""F2 AC-4 target-DSH: a real tool abort ends bash and its group (runtime and variables stay);
the panel's explicit stop also ends a running command and its group."""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F2Ac4CancelTargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = f15_env.run_scenario("f2-ac4-cancel")

    def test_bash_and_its_child_are_gone(self):
        self.assertEqual(self.result["alive"], [False, False])

    def test_runtime_and_variables_survive(self):
        self.assertTrue(self.result["sameRuntime"])
        self.assertEqual(self.result["after"]["outputs"], [{"text": "🔵 [INFO] 5"}])

    def test_an_obedient_group_does_not_wait_the_grace(self):
        self.assertLess(self.result["cancelMs"], 2500)


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F2Ac4StopTargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = f15_env.run_scenario("f2-ac4-stop")

    def test_panel_stop_ends_the_running_command_and_its_group(self):
        self.assertEqual(self.result["aliveBefore"], [True, True])
        self.assertEqual(self.result["aliveAfter"], [False, False])
        self.assertEqual(self.result["state"], "dead")


if __name__ == "__main__":
    unittest.main()
