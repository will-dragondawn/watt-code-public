"""F2 AC-2 target-DSH: cwd is the session root in a real runtime; no state carries over."""

import json
import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F2Ac2ShTargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = f15_env.run_scenario("f2-sh")

    def test_default_relative_absolute_and_stateless(self):
        cell = self.result["cwdCell"]
        self.assertEqual(cell["outcome"], {"kind": "ok"})
        text = cell["outputs"][0]["text"]
        self.assertEqual(
            json.loads(text[text.index('["') :]),
            ["root", "sub", "other", "rootunset\n"],
        )

    def test_a_bad_cwd_is_a_visible_standard_error_without_internals(self):
        outcome = self.result["badCwd"]["outcome"]
        self.assertEqual(outcome["kind"], "model_error")
        self.assertIn("not an existing directory", outcome["traceback"])
        self.assertNotIn("shell.py", outcome["traceback"])


if __name__ == "__main__":
    unittest.main()
