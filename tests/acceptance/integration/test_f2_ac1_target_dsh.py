"""F2 AC-1 target-DSH: sh output stays in variables; only shown text reaches the model."""

import re
import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F2Ac1ShTargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = f15_env.run_scenario("f2-sh")

    def test_unshown_output_never_reaches_the_model(self):
        tool = self.result["toolResult"]
        self.assertIn("[INFO] 0", tool)
        self.assertNotIn("f2-secret-out", tool)
        self.assertNotIn("f2-secret-err", tool)

    def test_the_explicit_exit_is_still_capped(self):
        # The content fills the 2048-byte limit; only the host's one line follows it.
        tool = self.result["toolResult"]
        match = re.search(
            r"\n\[truncated by execute_code: (\d+) of \d+ bytes\]\Z", tool
        )
        self.assertIsNotNone(match, tool[-120:])
        self.assertEqual(
            len(tool[: match.start()].encode("utf-8")), int(match.group(1))
        )
        self.assertLessEqual(int(match.group(1)), 2048)
        self.assertNotIn("x" * 3000, self.result["toolResult"])


if __name__ == "__main__":
    unittest.main()
