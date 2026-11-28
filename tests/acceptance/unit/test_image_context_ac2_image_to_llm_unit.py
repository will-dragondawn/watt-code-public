"""image-context AC-1/AC-2 unit (R1, R2): image_to_llm checks the path, records it in call order, and reads nothing."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402

INFO = "🔵 [INFO] "


class ImageContextAc2ImageToLlmUnit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="image-context-ac2-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.server = f2_shell.server(str(self.root))
        for name in ("one.png", "two.jpg"):
            (self.root / name).write_bytes(b"not read by the runtime")

    def run_cell(self, code: str) -> dict:
        return f2_shell.run(self.server, code)

    def test_text_and_images_keep_call_order(self):
        result = self.run_cell(
            'show_to_llm("a", size=10)\n'
            'r = image_to_llm("one.png")\n'
            'show_to_llm("b", size=10)\n'
            'image_to_llm("two.jpg")\n'
            "show_to_llm(repr(r), size=10)"
        )
        self.assertEqual(
            result,
            {
                "outputs": [
                    {"text": INFO + "a"},
                    {"image": str(self.root / "one.png")},
                    {"text": INFO + "b"},
                    {"image": str(self.root / "two.jpg")},
                    {"text": INFO + "None"},
                ],
                "outcome": {"kind": "ok"},
            },
        )

    def test_recorded_items_survive_an_exception(self):
        result = self.run_cell(
            'show_to_llm("a", size=10)\nimage_to_llm("one.png")\nraise ValueError("boom")'
        )
        self.assertEqual(
            result["outputs"],
            [{"text": INFO + "a"}, {"image": str(self.root / "one.png")}],
        )
        self.assertEqual(result["outcome"]["kind"], "model_error")
        self.assertIn("ValueError: boom", result["outcome"]["traceback"])

    def test_the_path_is_resolved_like_read_file_and_recorded_absolute(self):
        (self.root / "sub").mkdir()
        (self.root / "sub" / "deep.webp").write_bytes(b"x")
        result = self.run_cell(
            "import pathlib\n"
            'image_to_llm(pathlib.Path("sub") / "deep.webp")\n'
            'image_to_llm("sub/../one.png")\n'
            f"image_to_llm({str(self.root / 'two.jpg')!r})"
        )
        self.assertEqual(
            result["outputs"],
            [
                {"image": str(self.root / "sub" / "deep.webp")},
                {"image": str(self.root / "sub" / ".." / "one.png")},
                {"image": str(self.root / "two.jpg")},
            ],
        )

    def test_dot_dot_after_a_link_names_the_file_read_file_reads(self):
        # current -> photos/album; "current/../chart.png" is photos/chart.png to the file
        # system, while folding the text first would give the root's chart.png.
        (self.root / "photos" / "album").mkdir(parents=True)
        (self.root / "current").symlink_to("photos/album")
        (self.root / "chart.png").write_bytes(b"root")
        (self.root / "photos" / "chart.png").write_bytes(b"photos")
        result = self.run_cell(
            'show_to_llm(read_file("current/../chart.png"), size=500)\n'
            'image_to_llm("current/../chart.png")'
        )
        self.assertIn("photos", result["outputs"][0]["text"])
        recorded = result["outputs"][1]["image"]
        self.assertTrue(os.path.isabs(recorded))
        self.assertEqual(Path(recorded).read_bytes(), b"photos")

    def test_the_file_content_is_not_read(self):
        # A file nobody can open is still recorded: only stat is used.
        secret = self.root / "locked.png"
        secret.write_bytes(b"x")
        secret.chmod(0)
        self.addCleanup(secret.chmod, 0o600)
        result = self.run_cell('image_to_llm("locked.png")')
        self.assertEqual(result["outputs"], [{"image": str(secret)}])

    def test_missing_directory_and_other_non_regular_paths_raise_catchable_errors(self):
        os.mkdir(self.root / "folder")
        os.mkfifo(self.root / "pipe.png")
        result = self.run_cell(
            "seen = []\n"
            'for name, kind in (("nope.png", FileNotFoundError), ("folder", IsADirectoryError), ("pipe.png", OSError)):\n'
            "    try:\n"
            "        image_to_llm(name)\n"
            "    except kind as error:\n"
            "        seen.append((type(error).__mro__[1].__name__, str(error)))\n"
            "show_to_llm(repr(seen), size=400)"
        )
        self.assertEqual(result["outcome"], {"kind": "ok"})
        self.assertEqual(
            result["outputs"],
            [
                {
                    "text": INFO
                    + repr(
                        [
                            ("FileNotFoundError", "nope.png does not exist"),
                            ("IsADirectoryError", "folder is a directory"),
                            ("OSError", "pipe.png is not a regular file"),
                        ]
                    )
                }
            ],
        )

    def test_an_uncaught_path_error_is_model_visible_and_records_nothing(self):
        result = self.run_cell('image_to_llm("nope.png")')
        self.assertEqual(result["outputs"], [])
        self.assertEqual(
            result["outcome"],
            {"kind": "model_error", "traceback": "nope.png does not exist"},
        )

    def test_a_call_from_another_thread_is_dropped(self):
        result = self.run_cell(
            "import threading\n"
            't = threading.Thread(target=image_to_llm, args=("one.png",))\n'
            "t.start(); t.join()\n"
            'image_to_llm("two.jpg")'
        )
        self.assertEqual(result["outputs"], [{"image": str(self.root / "two.jpg")}])

    def test_the_docstring_is_the_sketch_text(self):
        self.assertEqual(
            self.server.cell.namespace["image_to_llm"].__doc__,
            "image_to_llm(path: str | os.PathLike[str]) -> None\n"
            "Show one image file (png, jpeg, webp, gif) to yourself. It appears in this cell's result, in call order with show_to_llm output. "
            "The file is read when the cell ends, so give each image its own file name; the file name is shown next to the image. "
            "An image that cannot be shown becomes one line saying why.",
        )


if __name__ == "__main__":
    unittest.main()
