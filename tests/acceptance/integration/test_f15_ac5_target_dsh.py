"""AC-5: per-message size and the final 2048-byte total both hold."""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F15Ac5TargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = f15_env.run_scenario("ac5-budget")

    def test_execute_content_is_capped_at_2048_utf8_bytes(self):
        # Five items of 258 + 555 + 106 + 13 + 2012 bytes and four newlines: 2948.
        result = self.result["executeResult"]
        note = "\n[truncated by execute_code: 2048 of 2948 bytes]"
        self.assertTrue(result.endswith(note), result[-120:])
        content = result[: -len(note)]
        self.assertEqual(len(content.encode("utf-8")), 2048)
        self.assertEqual(result.count("[truncated by execute_code"), 1)

    def test_size_bounds_each_body_and_its_note_follows(self):
        result = self.result["executeResult"]
        self.assertTrue(
            result.startswith(
                "🔵 [INFO] "
                + "X" * 200
                + "\n[truncated by show_to_llm: 200 of 5000 bytes]\n"
            )
        )
        self.assertIn(
            "中" * 166 + "\n[truncated by show_to_llm: 498 of 600 bytes]\n", result
        )
        self.assertIn(
            "B" * 50 + "\n[truncated by show_to_llm: 50 of 100 bytes]\n", result
        )

    def test_complete_content_is_capped_at_2048_utf8_bytes(self):
        self.assertLessEqual(self.result["completeBytes"], 2048)
        self.assertGreater(self.result["completeBytes"], 0)


if __name__ == "__main__":
    unittest.main()
