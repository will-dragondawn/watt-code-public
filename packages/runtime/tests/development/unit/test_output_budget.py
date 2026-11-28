"""show_to_llm keeps its per-item UTF-8 budget and refuses invalid arguments.

`size` bounds the body alone and the truncation note follows it; the whole
item (label, body, note) stays within showMaxBytes. There is no cumulative
accounting, so several oversized items each stay within their own budget.
"""

import sys
import unittest
from pathlib import Path

PARALLEL = True

RUNTIME = Path(__file__).resolve().parents[3] / "watt_code_runtime"
sys.path.insert(0, str(RUNTIME))
import output  # noqa: E402

MISSING = object()
LABELS = {
    "debug": "⚪ [DEBUG] ",
    "info": "🔵 [INFO] ",
    "warn": "🟠 [WARN] ",
    "error": "🔴 [ERROR] ",
}
INFO_LABEL = LABELS["info"]


def emit(value, size=MISSING, level="info"):
    items: list[str] = []
    show = output.bind_show_to_llm(items.append, lambda: 2048)
    if size is MISSING:
        show(value)
    else:
        show(value, size=size, level=level)
    return items


def byte_length(text: str) -> int:
    return len(text.encode("utf-8"))


def body(item: str) -> str:
    for label in LABELS.values():
        if item.startswith(label):
            return item[len(label) :]
    raise AssertionError(f"item has no level label: {item!r}")


class ShowToLlmBudgetTest(unittest.TestCase):
    def test_labels_and_verbatim_strings(self):
        for level, label in LABELS.items():
            self.assertEqual(emit("x", size=16, level=level), [label + "x"])
        self.assertEqual(emit("a\nb", size=16), [INFO_LABEL + "a\nb"])

    def test_non_strings_render_with_repr(self):
        self.assertEqual(emit(42, size=16), [INFO_LABEL + "42"])
        self.assertEqual(emit({"k": [1, 2]}, size=64), [INFO_LABEL + "{'k': [1, 2]}"])

    def test_size_is_a_required_positive_integer(self):
        with self.assertRaises(output.ModelVisibleError):
            emit("x")
        for size in (True, 0, -3, 1.5, "16"):
            with self.subTest(size=size):
                with self.assertRaises(output.ModelVisibleError):
                    emit("x", size=size)
        with self.assertRaises(output.ModelVisibleError):
            emit("x", size=16, level="trace")

    def test_an_invalid_argument_never_renders_the_value(self):
        with self.assertRaises(output.ModelVisibleError) as caught:
            emit("SECRET-MARKER", size=-1)
        self.assertNotIn("SECRET-MARKER", str(caught.exception))

    def test_the_system_cap_applies_above_a_huge_size(self):
        items = emit("X" * 5000, size=10**9)
        self.assertEqual(len(items), 1)
        self.assertLessEqual(byte_length(items[0]), 2048)
        note = "\n[truncated by show_to_llm: 1989 of 5000 bytes]"
        self.assertEqual(items[0], INFO_LABEL + "X" * 1989 + note)
        self.assertEqual(byte_length(items[0]), 2048)

    def test_size_bounds_the_body_and_the_note_follows_it(self):
        for size in (1, 30, 64, 1000):
            with self.subTest(size=size):
                note = f"\n[truncated by show_to_llm: {size} of 5000 bytes]"
                self.assertEqual(
                    emit("a" * 5000, size=size), [INFO_LABEL + "a" * size + note]
                )
        # Exactly size bytes: nothing is cut and there is no note.
        self.assertEqual(emit("a" * 64, size=64), [INFO_LABEL + "a" * 64])

    def test_a_size_near_the_system_cap_keeps_the_whole_item_within_it(self):
        budget = 2048 - byte_length(INFO_LABEL)
        note_bytes = byte_length("\n[truncated by show_to_llm: 1989 of 5000 bytes]")
        for size in (budget - note_bytes, budget - note_bytes + 1, budget - 1, budget):
            with self.subTest(size=size):
                (item,) = emit("b" * 5000, size=size)
                shown = min(size, budget - note_bytes)
                self.assertEqual(
                    item,
                    INFO_LABEL
                    + "b" * shown
                    + f"\n[truncated by show_to_llm: {shown} of 5000 bytes]",
                )
                self.assertLessEqual(byte_length(item), 2048)

    def test_every_level_stays_within_the_system_cap(self):
        for level, label in LABELS.items():
            with self.subTest(level=level):
                (item,) = emit("c" * 5000, size=10**9, level=level)
                self.assertEqual(byte_length(item), 2048)
                self.assertTrue(item.startswith(label))

    def test_chinese_and_emoji_truncate_on_character_boundaries(self):
        chinese = emit("汉" * 1000, size=300)
        self.assertEqual(
            body(chinese[0]),
            "汉" * 100 + "\n[truncated by show_to_llm: 300 of 3000 bytes]",
        )
        # 150 falls inside a 4-byte character: the body ends before it.
        emoji = emit("😀" * 100, size=150)
        self.assertEqual(
            body(emoji[0]), "😀" * 37 + "\n[truncated by show_to_llm: 148 of 400 bytes]"
        )
        # Every retained character is intact: no U+FFFD and valid UTF-8 round-trip.
        self.assertNotIn("\ufffd", emoji[0])
        self.assertEqual(emoji[0].encode("utf-8").decode("utf-8"), emoji[0])

    def test_a_size_smaller_than_one_character_shows_only_the_note(self):
        self.assertEqual(
            emit("汉" * 10, size=2),
            [INFO_LABEL + "\n[truncated by show_to_llm: 0 of 30 bytes]"],
        )

    def test_the_empty_value_still_counts_the_label(self):
        self.assertEqual(emit("", size=16), [INFO_LABEL])

    def test_no_cumulative_budget_across_calls(self):
        items = []
        show = output.bind_show_to_llm(items.append, lambda: 2048)
        for _ in range(3):
            show("y" * 100, size=100)
        self.assertEqual(len(items), 3)
        self.assertEqual(items, [INFO_LABEL + "y" * 100] * 3)

    def test_a_large_size_is_still_clamped_per_item(self):
        items = []
        show = output.bind_show_to_llm(items.append, lambda: 2048)
        for _ in range(2):
            show("z" * 4096, size=4096)
        self.assertEqual(len(items), 2)
        for item in items:
            self.assertLessEqual(byte_length(item), 2048)


if __name__ == "__main__":
    unittest.main()
