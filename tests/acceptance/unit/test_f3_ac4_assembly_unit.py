"""F3 AC-4 unit: the result limit counts only model content; each level pays its own prefix.

The host fits a model traceback and the show_to_llm items into resultMaxBytes,
cutting where the limit falls; system text (the truncation line, the
interrupted line) is outside the count. In the runtime, every level's prefix comes out of the per-message
limit, so no level can produce an item larger than the limit.
"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
HELPER = Path(__file__).resolve().parent / "helpers" / "f15_unit.mjs"
PLUGIN = ROOT / "packages" / "dsh-plugin"
sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402, F401  (puts the runtime package on sys.path)
import output  # noqa: E402

CUT = "\n[truncated by execute_code: {} of {} bytes]"
SHOW_NOTE = "\n[truncated by show_to_llm: 2020 of 9000 bytes]"


def run_scenario(name: str) -> dict:
    completed = subprocess.run(
        ["node", str(HELPER), name],
        env={**os.environ, "F15_PLUGIN_ROOT": str(PLUGIN)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"helper {name} failed:\n{completed.stdout}\n{completed.stderr}"
        )
    return json.loads(completed.stdout.strip().splitlines()[-1])


@unittest.skipUnless(
    (PLUGIN / "dist" / "finalize.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class F3Ac4AssemblyUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run_scenario("assembly")

    def test_content_that_fits_is_shown_whole(self):
        # 1992 + 1 + 14 = 2007 bytes under a 2048 limit: both items, no omitted line.
        self.assertEqual(self.result["fitsBytes"], 2007)
        self.assertTrue(self.result["fits"].endswith("🔵 [INFO] ok"))
        self.assertNotIn("truncated", self.result["fits"])

    def test_the_truncation_line_is_appended_outside_the_limit(self):
        expected = "x" * 2048 + CUT.format(2048, 2051)
        self.assertEqual(self.result["full"], expected)
        self.assertLessEqual(self.result["fullBytes"] - 2048, 80)

    def test_the_item_that_does_not_fit_is_cut_where_the_limit_falls(self):
        # 1000 + 1 + 1100 + 1 + 1 = 2103 bytes: the second item keeps 1047 bytes.
        self.assertEqual(
            self.result["stops"],
            "a" * 1000 + "\n" + "b" * 1047 + CUT.format(2048, 2103),
        )

    def test_content_of_exactly_the_limit_is_not_cut(self):
        self.assertEqual(self.result["exact"], "a" * 1000 + "\n" + "b" * 1047)

    def test_the_cut_falls_on_a_character_boundary(self):
        self.assertEqual(self.result["wide"], "中" * 682 + CUT.format(2046, 3000))

    def test_there_is_one_truncation_line_however_much_is_left_out(self):
        self.assertEqual(self.result["tiny"], "q" * 2048 + CUT.format(2048, 2054))
        for name in ("full", "stops", "traceback", "tracebackOnly", "wide", "tiny"):
            self.assertEqual(
                self.result[name].count("[truncated by execute_code"), 1, name
            )

    def test_a_cut_inside_the_show_to_llm_note_leaves_the_host_line_on_its_own(self):
        # 2020 body bytes, then 28 bytes of the item's own note fit.
        item = "z" * 2020 + SHOW_NOTE
        total = len(item) + 1 + 2
        self.assertEqual(
            self.result["insideNote"], item[:2048] + CUT.format(2048, total)
        )
        lines = self.result["insideNote"].split("\n")
        self.assertEqual(lines[-2], "[truncated by show_to_llm: ")
        self.assertEqual(lines[-1], CUT.format(2048, total)[1:])

    def test_system_lines_are_not_counted_but_a_traceback_is(self):
        self.assertIn("x" * 2048, self.result["interrupted"])
        self.assertTrue(
            self.result["interrupted"].startswith("This execution was interrupted")
        )
        self.assertEqual(
            self.result["traceback"],
            "T" * 2000 + "\n" + "y" * 47 + CUT.format(2048, 2101),
        )
        # A traceback over the limit alone is cut the same way, with the same line.
        self.assertEqual(
            self.result["tracebackOnly"], "T" * 2048 + CUT.format(2048, 3002)
        )

    def test_many_short_items_are_measured_once(self):
        self.assertEqual(self.result["manyCount"], 8000)
        self.assertLess(self.result["manyMs"], 250)


class F3Ac4LevelPrefixUnit(unittest.TestCase):
    def test_no_level_exceeds_the_per_message_limit(self):
        for limit in output.SHOW_LIMIT_CHOICES[:2]:
            for level in output.LOG_LEVELS:
                delivered: list[str] = []
                show = output.bind_show_to_llm(
                    delivered.append, lambda limit=limit: limit
                )
                show("a" * 50000, size=100000, level=level)
                (text,) = delivered
                self.assertLessEqual(len(text.encode("utf-8")), limit, (limit, level))
                self.assertTrue(text.startswith(output.LEVEL_PREFIXES[level]))
                self.assertEqual(len(text.encode("utf-8")), limit, (limit, level))
                self.assertRegex(
                    text, r"\n\[truncated by show_to_llm: \d+ of 50000 bytes\]$"
                )


if __name__ == "__main__":
    unittest.main()
