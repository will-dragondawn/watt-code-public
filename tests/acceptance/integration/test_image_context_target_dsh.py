"""image-context AC-1 to AC-5 on the target DSH: the real plugins and runtime, the target's attachment store, its MockAdapter declaring image input.

One helper process per scenario (see helpers/ic-target-dsh.mts). Every check
reads the tool result as the model was sent it.
"""

import os
import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f1_env  # noqa: E402

HELPER = HELPERS / "ic-target-dsh.mts"
INFO = "🔵 [INFO] "
MODEL_REASON = "the current model does not accept images"
UNKNOWN_REASON = "could not determine whether the current model accepts images"
TYPE_REASON = "not an accepted image file name (png, jpeg, webp, gif)"
READ_REASON = "the file could not be read as a regular file"


def run(name: str) -> dict:
    return f1_env.run_scenario(name, helper_source=HELPER, timeout=240)


def not_shown(cwd: str, name: str, reason: str) -> str:
    return f"[image not shown: {os.path.realpath(cwd)}/{name}: {reason}]"


def note(shown: int, total: int) -> str:
    return f"[truncated by execute_code: {shown} of {total} bytes]"


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class ImageContextAc1Blocks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("blocks")

    def test_the_services_are_there(self):
        self.assertEqual(self.r["services"], {"attachments": True, "llm": True})

    def test_text_and_images_reach_the_model_in_call_order(self):
        ok = self.r["ok"]
        self.assertEqual(ok["kinds"], ["text", "image", "text", "image"])
        self.assertEqual(ok["texts"], [INFO + "a", INFO + "b"])
        self.assertFalse(ok["isError"])
        self.assertTrue(ok["loggedSame"])

    def test_each_reference_is_named_by_its_file_and_keeps_the_source_size(self):
        ok = self.r["ok"]
        self.assertEqual(ok["names"], ["one.png", "two.jpg"])
        self.assertEqual(ok["media"], ["image/png", "image/jpeg"])
        self.assertEqual(
            ok["dims"],
            [{"width": 320, "height": 200}, {"width": 3000, "height": 2500}],
        )

    def test_both_images_are_in_the_attachment_store(self):
        self.assertEqual(self.r["ok"]["newFiles"], 2)
        for attachment_id in self.r["ids"]:
            digest = attachment_id.removeprefix("sha256:")
            self.assertIn(f"/v1/objects/{digest[:2]}/{digest}", self.r["stored"])

    def test_the_same_cell_raising_is_the_first_sketch_example(self):
        raised = self.r["raised"]
        self.assertEqual(raised["kinds"], ["text", "image", "text", "image"])
        self.assertEqual(
            raised["texts"],
            [
                'Traceback (most recent call last):\n  File "<cell>", line 5, in <module>\nValueError: boom\n'
                + INFO
                + "a",
                INFO + "b",
            ],
        )
        self.assertTrue(raised["sameRefs"])

    def test_a_cell_without_images_is_one_text_block(self):
        self.assertEqual(self.r["plain"], [{"type": "text", "text": f"{INFO}a\n{INFO}b"}])  # fmt: skip
        # The context line is a block of its own before the output, ending its line.
        self.assertRegex(
            self.r["plainContext"],
            r"^\[context at the start of this step: [\d,]+ / 10,000 tokens\]\n$",
        )
        self.assertEqual(self.r["turnEnds"], ["completed"] * 3)


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class ImageContextAc2Refused(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("refused")
        cls.cwd = cls.r["cwd"]

    def only_text(self, name: str, expected: str) -> None:
        turn = self.r[name]
        self.assertEqual((turn["kinds"], turn["texts"]), (["text"], [expected]), name)
        self.assertEqual(turn["newFiles"], 0, name)

    def test_path_errors_are_caught_in_the_cell_and_leave_no_item(self):
        self.only_text("caught", INFO + "['FileNotFoundError', 'IsADirectoryError']")

    def test_a_file_name_that_is_not_an_image(self):
        self.only_text("badName", f"{INFO}t\n" + not_shown(self.cwd, "notes.txt", TYPE_REASON))  # fmt: skip

    def test_a_png_name_with_other_content(self):
        self.only_text("notAnImage", f"{INFO}t\n" + not_shown(self.cwd, "fake.png", "INVALID_IMAGE"))  # fmt: skip

    def test_one_bad_image_keeps_the_good_one_of_its_batch_out_too(self):
        self.only_text(
            "oneBadSpoilsTheBatch",
            not_shown(self.cwd, "good.png", "INVALID_IMAGE")
            + f"\n{INFO}t\n"
            + not_shown(self.cwd, "fake.png", "INVALID_IMAGE"),
        )

    def test_a_model_that_does_not_declare_image_input(self):
        self.only_text("textModel", f"{INFO}t\n" + not_shown(self.cwd, "good.png", MODEL_REASON))  # fmt: skip

    def test_model_information_that_cannot_be_had(self):
        self.assertTrue(self.r["markerUsed"])
        self.only_text("unknownModel", f"{INFO}t\n" + not_shown(self.cwd, "good.png", UNKNOWN_REASON))  # fmt: skip

    def test_the_same_good_image_is_shown_once_nothing_is_in_its_way(self):
        turn = self.r["goodStillWorks"]
        self.assertEqual((turn["kinds"], turn["newFiles"]), (["image"], 1))

    def test_a_file_one_byte_over_the_single_limit(self):
        turn = self.r["overSingleLimit"]
        self.assertEqual(turn["kinds"], ["image", "text"])
        self.assertEqual(turn["texts"], [not_shown(self.r["smallCwd"], "big.png", "IMAGE_TOO_LARGE")])  # fmt: skip


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class ImageContextAc3Pipe(unittest.TestCase):
    def test_a_path_that_became_a_pipe_is_not_waited_on(self):
        r = run("pipe")
        turn = r["swapped"]
        self.assertEqual(turn["kinds"], ["text", "image", "text"])
        self.assertEqual(turn["texts"], [not_shown(r["cwd"], "p.png", READ_REASON), INFO + "t"])  # fmt: skip
        self.assertLess(turn["ms"], 2000)


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class ImageContextAc4Limits(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.r = run("limits")
        cls.max = cls.r["max"]
        cls.lines = "\n".join(
            not_shown(
                cls.r["cwd"], f"{cls.r['dir']}/n{index:02d}.png", "TOO_MANY_IMAGES"
            )
            for index in range(cls.max + 1)
        )

    def test_one_image_over_the_stores_batch_count_shows_none(self):
        # Invariant 1's refusal test: the count comes from the store, not from this file.
        turn = self.r["oneOver"]
        self.assertEqual((turn["kinds"], turn["texts"]), (["text"], [self.lines]))
        self.assertEqual(turn["newFiles"], 0)

    def test_exactly_the_batch_count_shows_all(self):
        turn = self.r["exactly"]
        self.assertEqual(turn["kinds"], ["image"] * self.max)
        self.assertEqual(turn["newFiles"], self.max)

    def test_not_shown_lines_over_the_result_limit_are_cut_with_the_truncation_line(
        self,
    ):
        total = len(self.lines.encode())
        self.assertGreater(total, 2048)
        turn = self.r["linesOverLimit"]
        self.assertEqual(turn["kinds"], ["text"])
        self.assertEqual(turn["texts"], [self.lines[:2048] + "\n" + note(2048, total)])

    def test_text_over_the_limit_with_images_is_the_second_sketch_example(self):
        traceback = 'Traceback (most recent call last):\n  File "<cell>", line 5, in <module>\nValueError: ' + "x" * 800  # fmt: skip
        whole = (traceback + "\n" + INFO + "a" * 1500 + "\n" + INFO + "b").encode()
        turn = self.r["textOverLimit"]
        self.assertEqual(turn["kinds"], ["text", "image", "image"])
        self.assertEqual(
            turn["texts"],
            [whole[:2048].decode() + "\n" + note(2048, len(whole))],
        )


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class ImageContextAc5Swap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("swap")

    def test_the_cycle_with_the_image_is_swapped_out(self):
        self.assertEqual(self.r["turnEnds"], ["completed"])
        self.assertEqual(self.r["prunes"], 1)
        self.assertTrue(self.r["imageResultShadowed"])
        self.assertEqual((self.r["imageBeforeSwap"], self.r["imageAfterSwap"]), (True, False))  # fmt: skip

    def test_invariant_3_holds_with_an_image_in_the_log(self):
        self.assertTrue(self.r["rebuiltEqualsLive"])
        self.assertTrue(self.r["controlWithoutSwapDetected"])
        self.assertTrue(self.r["controlInMemoryDropDetected"])

    def test_the_swapped_out_file_marks_the_image_and_keeps_the_call(self):
        self.assertEqual(self.r["swappedOutAround"], [INFO + "a", "[image]", INFO + "b"])  # fmt: skip
        self.assertTrue(self.r["swappedOutHasCall"])

    def test_calling_again_shows_the_image_again(self):
        self.assertEqual(self.r["shownAgain"], ["text", "image", "text"])
        self.assertTrue(self.r["sameObject"])
        self.assertEqual(self.r["turnEndsAfter"], ["completed", "completed"])


if __name__ == "__main__":
    unittest.main()
