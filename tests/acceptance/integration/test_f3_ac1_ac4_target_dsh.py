"""F3 AC-1 / AC-4 target-DSH: read_file through the single exit; adjustable output limits.

Everything goes through the real host, runtime and management RPC with a
MockAdapter; nothing calls a real model.
"""

import re
import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402

INFO = "🔵 [INFO] "
SIZE_NOTE = re.compile(r"\n\[truncated by show_to_llm: (\d+) of (\d+) bytes\]")
# 2048 less the 12-byte prefix and this 48-byte note.
LIMIT_NOTE = "\n[truncated by show_to_llm: 1988 of 10000 bytes]"


def limits(show: int, result: int) -> dict:
    return {"v": 1, "showMaxBytes": show, "resultMaxBytes": result}


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F3Ac4LimitsTargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f15_env.run_scenario("f3-limits")

    def test_the_defaults_and_refused_values(self):
        self.assertEqual(
            self.r["defaults"], {"v": 2, "ok": True, "value": limits(131072, 262144)}
        )
        self.assertEqual(
            [reply["code"] for reply in self.r["refused"]], ["BAD_REQUEST"] * 3
        )
        self.assertTrue(self.r["setSmall"]["ok"])

    def test_two_kb_cuts_at_the_system_limit(self):
        small = self.r["small"]
        self.assertEqual(small, INFO + "A" * 1988 + LIMIT_NOTE)
        self.assertEqual(len(small.encode("utf-8")), 2048)

    def test_large_limits_show_the_whole_item_and_size_still_cuts(self):
        whole, cut = self.r["large"].split("\n" + INFO)
        self.assertEqual(whole, INFO + "A" * 10000)
        # size bounds the body alone; the note follows it.
        self.assertEqual(
            cut, "A" * 500 + "\n[truncated by show_to_llm: 500 of 10000 bytes]"
        )

    def test_complete_stays_at_2048(self):
        self.assertLessEqual(self.r["completeBytes"], 2048)
        self.assertGreater(self.r["completeBytes"], 1000)

    def test_a_change_during_a_cell_does_not_affect_it(self):
        self.assertEqual(self.r["midway"], INFO + "C" * 10000)

    def test_the_setting_survives_a_restart(self):
        self.assertEqual(self.r["afterRestart"]["value"], limits(32768, 524288))

    def test_a_damaged_record_falls_back_and_is_reported_until_replaced(self):
        bad = self.r["badRead"]
        self.assertEqual((bad["ok"], bad["code"]), (False, "BAD_REQUEST"))
        self.assertIn("the stored output limits are invalid", bad["message"])
        self.assertEqual(self.r["badResult"], INFO + "E" * 10000)  # the 128KB default
        self.assertIn("the stored output limits are invalid", self.r["launcher"])
        self.assertTrue(self.r["repaired"]["ok"])
        self.assertEqual(self.r["afterRepair"]["value"], limits(8192, 8192))


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F3Ac1ReadTargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f15_env.run_scenario("f3-read")

    def test_a_read_that_is_not_shown_never_reaches_the_model(self):
        self.assertNotIn("F3-READ-SENTINEL", self.r["quiet"])
        self.assertIn(INFO + "60", self.r["quiet"])

    def test_continuing_from_the_last_visible_line_misses_nothing(self):
        lines: dict[int, str] = {}
        for shown in self.r["reads"]:
            body = shown.removeprefix(INFO)
            match = SIZE_NOTE.search(body)
            self.assertIsNotNone(match, body[-200:])
            visible = body[: match.start()].split("\n")[1:]  # drop the header line
            for line in visible[:-1]:  # the last visible line may be cut
                number, text = line.split(": ", 1)
                lines[int(number)] = text
        expected = self.r["text"].split("\n")
        self.assertEqual(sorted(lines), list(range(1, len(lines) + 1)))
        self.assertGreater(len(lines), 100)
        for number, text in lines.items():
            self.assertEqual(text, expected[number - 1])

    def test_no_limit_value_reaches_the_model_visible_text(self):
        # System prompt, tool descriptions (the whole first request) and help().
        numbers = re.compile(
            r"\b(?:2048|8192|32768|131072|262144|524288)\b"
            r"|\b(?:2|8|32|128|256|512)\s?(?:KB|KiB|kB)\b"
        )
        self.assertIn("read_file(path: str | os.PathLike[str]", self.r["helps"])
        self.assertNotIn("[truncated", self.r["helps"])
        for name in ("request", "helps"):
            self.assertEqual(numbers.findall(self.r[name]), [], name)

    def test_the_request_carries_the_file_functions(self):
        self.assertIn("# FUNCTIONS", self.r["request"])
        self.assertIn("read_file(path: str | os.PathLike[str]", self.r["request"])

    def test_a_300kb_line_is_read_whole_in_slices(self):
        joined = "".join(self.r["slices"])
        self.assertEqual(
            joined,
            "long.txt: lines 1-1 of 1 (end of file)\n1: " + "abcdefghij" * 30000,
        )
        self.assertEqual(len(joined), self.r["length"])
        self.assertFalse(any("[truncated" in piece for piece in self.r["slices"]))


if __name__ == "__main__":
    unittest.main()
