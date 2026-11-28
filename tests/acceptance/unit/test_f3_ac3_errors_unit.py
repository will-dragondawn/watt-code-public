"""F3 AC-3 unit: only UTF-8 regular files; session-root paths; the fixed error table."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402


class F3Ac3ErrorsUnit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="f3-ac3-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.server = f2_shell.server(str(self.root))
        ns = self.server.cell.namespace
        self.read_file = ns["read_file"]
        self.write_file = ns["write_file"]
        self.edit_file = ns["edit_file"]
        (self.root / "dir").mkdir()
        os.mkfifo(self.root / "fifo")
        (self.root / "nul.bin").write_bytes(b"a\0b\n")
        (self.root / "latin1.txt").write_bytes(b"caf\xe9\n")
        (self.root / "ok.txt").write_text("hello\n")
        locked = self.root / "locked.txt"
        locked.write_text("x\n")
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o600)

    def assert_error(self, call, kind: type, text: str) -> None:
        with self.assertRaises(kind) as caught:
            call()
        self.assertEqual(str(caught.exception), text)

    def test_the_error_table(self):
        rows = [
            (
                lambda: self.read_file(3),
                TypeError,
                "path must be a str or an os.PathLike",
            ),
            (
                lambda: self.read_file(b"ok.txt"),
                TypeError,
                "path must be a str or an os.PathLike",
            ),
            (
                lambda: self.edit_file("ok.txt", b"h", "j"),
                TypeError,
                "old and new must be str and replace_all must be a bool",
            ),
            (
                lambda: self.edit_file("ok.txt", "h", "j", replace_all=1),
                TypeError,
                "old and new must be str and replace_all must be a bool",
            ),
            (
                lambda: self.write_file("ok.txt", b"x"),
                TypeError,
                "content must be a str",
            ),
            (
                lambda: self.read_file("missing.txt"),
                FileNotFoundError,
                "missing.txt does not exist",
            ),
            (
                lambda: self.edit_file("missing.txt", "a", "b"),
                FileNotFoundError,
                "missing.txt does not exist",
            ),
            (lambda: self.read_file("dir"), IsADirectoryError, "dir is a directory"),
            (
                lambda: self.edit_file("dir", "a", "b"),
                IsADirectoryError,
                "dir is a directory",
            ),
            (lambda: self.read_file("fifo"), ValueError, "fifo is not a regular file"),
            (
                lambda: self.edit_file("fifo", "a", "b"),
                ValueError,
                "fifo is not a regular file",
            ),
            (
                lambda: self.write_file("fifo", "x"),
                ValueError,
                "fifo is not a regular file",
            ),
            (
                lambda: self.read_file("nul.bin"),
                ValueError,
                "nul.bin is not a UTF-8 text file",
            ),
            (
                lambda: self.edit_file("latin1.txt", "caf", "x"),
                ValueError,
                "latin1.txt is not a UTF-8 text file",
            ),
            (
                lambda: self.read_file("locked.txt"),
                PermissionError,
                "Permission denied: locked.txt",
            ),
            (
                lambda: self.write_file("ok.txt/inner.txt", "x"),
                NotADirectoryError,
                "Not a directory: ok.txt/inner.txt",
            ),
        ]
        for call, kind, text in rows:
            with self.subTest(text=text):
                self.assert_error(call, kind, text)
        self.assertEqual((self.root / "latin1.txt").read_bytes(), b"caf\xe9\n")

    def test_relative_paths_start_at_the_session_root(self):
        elsewhere = tempfile.mkdtemp(prefix="f3-ac3-cwd-")
        self.addCleanup(shutil.rmtree, elsewhere, ignore_errors=True)
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(elsewhere)
        self.assertEqual(
            self.read_file("ok.txt"), "ok.txt: lines 1-1 of 1 (end of file)\n1: hello"
        )
        self.write_file("sub/new.txt", "n\n")
        self.assertTrue((self.root / "sub/new.txt").exists())
        absolute = str(self.root / "ok.txt")
        self.assertTrue(self.read_file(absolute).startswith(f"{absolute}: lines 1-1"))

    def test_model_code_can_catch_and_uncaught_errors_show_their_text(self):
        caught = f2_shell.run(
            self.server,
            "try:\n    read_file('missing.txt')\nexcept FileNotFoundError as e:\n    show_to_llm(str(e), size=64)",
        )
        self.assertEqual(
            caught["outputs"], [{"text": "🔵 [INFO] missing.txt does not exist"}]
        )
        for code, text in (
            ("read_file('dir')", "dir is a directory"),
            ("edit_file('ok.txt', 'zzz', 'q')", "old was not found in ok.txt"),
            ("read_file('locked.txt')", "Permission denied: locked.txt"),
            (
                "read_file('a\\x00b')",
                "path contains an embedded null byte: 'a\\x00b'",
            ),
            (
                "write_file('a\\x00b', '')",
                "path contains an embedded null byte: 'a\\x00b'",
            ),
            (
                "edit_file('a\\x00b', 'x', 'y')",
                "path contains an embedded null byte: 'a\\x00b'",
            ),
        ):
            result = f2_shell.run(self.server, code)
            self.assertEqual(
                result["outcome"], {"kind": "model_error", "traceback": text}, code
            )


if __name__ == "__main__":
    unittest.main()
