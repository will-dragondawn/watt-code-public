"""F3 AC-2 unit: write_file and edit_file write the right bytes, atomically."""

import errno
import os
import shutil
import signal
import stat
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402

files = f2_shell.files


def mode_of(path: Path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


class F3Ac2WriteEditUnit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="f3-ac2-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.server = f2_shell.server(str(self.root))
        ns = self.server.cell.namespace
        self.write_file, self.edit_file = ns["write_file"], ns["edit_file"]

    def leftovers(self) -> list[str]:
        return [
            str(path.relative_to(self.root))
            for path in self.root.rglob("*")
            if path.name.endswith(".tmp")
        ]

    # write_file

    def test_new_file_bytes_parents_and_umask(self):
        content = "a\r\nb\n中文\n"
        previous = os.umask(0o027)
        self.addCleanup(os.umask, previous)
        self.assertIsNone(self.write_file("a/b/c.py", content))
        target = self.root / "a/b/c.py"
        self.assertEqual(target.read_bytes(), content.encode("utf-8"))
        self.assertEqual(mode_of(target), 0o640)
        self.assertEqual(self.leftovers(), [])

    def test_overwrite_keeps_permissions_and_a_directory_is_refused(self):
        target = self.root / "run.sh"
        target.write_text("old")
        os.chmod(target, 0o751)
        self.write_file("run.sh", "new")
        self.assertEqual((target.read_text(), mode_of(target)), ("new", 0o751))
        (self.root / "dir").mkdir()
        with self.assertRaises(IsADirectoryError) as caught:
            self.write_file("dir", "x")
        self.assertEqual(str(caught.exception), "dir is a directory")

    def test_links_write_to_their_target_dangling_included(self):
        (self.root / "real.txt").write_text("old")
        os.symlink("real.txt", self.root / "link.txt")
        self.write_file("link.txt", "new")
        self.assertTrue(os.path.islink(self.root / "link.txt"))
        self.assertEqual((self.root / "real.txt").read_text(), "new")
        os.symlink("sub/missing.txt", self.root / "dangling.txt")
        self.write_file("dangling.txt", "made")
        self.assertTrue(os.path.islink(self.root / "dangling.txt"))
        self.assertEqual((self.root / "sub/missing.txt").read_text(), "made")

    # edit_file

    def test_a_unique_match_is_replaced_and_misses_change_nothing(self):
        target = self.root / "m.py"
        target.write_bytes(b"x = 1\ny = 1\nx = 1\n")
        self.edit_file("m.py", "y = 1", "y = 2")
        self.assertEqual(target.read_bytes(), b"x = 1\ny = 2\nx = 1\n")
        before = target.read_bytes()
        cases = [
            (
                ("m.py", "x = 1", "x = 3"),
                "old matched 2 times in m.py; provide a more specific old or pass replace_all=True",
            ),
            (("m.py", "zzz", "q"), "old was not found in m.py"),
            (("m.py", "", "q"), "old must be a non-empty string"),
            (("m.py", "x = 1", "x = 1"), "old and new must differ"),
        ]
        for args, text in cases:
            with self.assertRaises(ValueError) as caught:
                self.edit_file(*args)
            self.assertEqual(str(caught.exception), text)
            self.assertEqual(target.read_bytes(), before)
        self.edit_file("m.py", "x = 1", "x = 3", replace_all=True)
        self.assertEqual(target.read_bytes(), b"x = 3\ny = 2\nx = 3\n")

    def test_line_endings_bom_and_permissions(self):
        crlf = self.root / "crlf.txt"
        crlf.write_bytes(b"\xef\xbb\xbfa\r\nb\r\nc\r\n")
        os.chmod(crlf, 0o600)
        self.edit_file("crlf.txt", "a\nb", "A\r\nB")
        self.assertEqual(crlf.read_bytes(), b"\xef\xbb\xbfA\r\nB\r\nc\r\n")
        self.assertEqual(mode_of(crlf), 0o600)
        lf = self.root / "lf.txt"
        lf.write_bytes(b"a\nb\n")
        self.edit_file("lf.txt", "b", "c")
        self.assertEqual(lf.read_bytes(), b"a\nc\n")
        mixed = self.root / "mixed.txt"
        mixed.write_bytes(b"a\r\nb\r\nc\nd\r\n")  # more CRLF: the file becomes CRLF
        self.edit_file("mixed.txt", "d", "e")
        self.assertEqual(mixed.read_bytes(), b"a\r\nb\r\nc\r\ne\r\n")
        # Equal only after the newline normalization: nothing would change.
        with self.assertRaises(ValueError):
            self.edit_file("crlf.txt", "A\r\nB", "A\nB")

    def test_edit_through_a_link_keeps_the_link(self):
        (self.root / "real.py").write_text("v = 1\n")
        os.symlink("real.py", self.root / "alias.py")
        self.edit_file("alias.py", "v = 1", "v = 2")
        self.assertTrue(os.path.islink(self.root / "alias.py"))
        self.assertEqual((self.root / "real.py").read_text(), "v = 2\n")

    # atomic write-back

    def test_an_error_before_the_rename_leaves_the_file_unchanged(self):
        target = self.root / "keep.txt"
        target.write_text("old\n")
        real_replace = os.replace

        def failing(*args, **kwargs):
            raise OSError(errno.EIO, "Input/output error")

        os.replace = failing
        self.addCleanup(setattr, os, "replace", real_replace)
        for call in (
            lambda: self.write_file("keep.txt", "new\n"),
            lambda: self.edit_file("keep.txt", "old", "new"),
        ):
            with self.assertRaises(OSError) as caught:
                call()
            self.assertEqual(str(caught.exception), "Input/output error: keep.txt")
            self.assertEqual(target.read_text(), "old\n")
            self.assertEqual(self.leftovers(), [])

    def test_an_interrupt_while_writing_lands_after_the_new_content(self):
        previous = signal.signal(signal.SIGINT, self.server._on_sigint)
        self.addCleanup(signal.signal, signal.SIGINT, previous)
        real_fsync = os.fsync

        def interrupting(fd):
            os.kill(os.getpid(), signal.SIGINT)  # arrives inside the write-back
            real_fsync(fd)

        os.fsync = interrupting
        self.addCleanup(setattr, os, "fsync", real_fsync)
        target = self.root / "w.txt"
        target.write_text("old\n")
        for code, expected in (
            ("write_file('w.txt', 'new\\n')", "new\n"),
            ("edit_file('w.txt', 'new', 'newer')", "newer\n"),
        ):
            result = f2_shell.run(self.server, code)
            self.assertEqual(result["outcome"], {"kind": "interrupted"}, code)
            self.assertEqual(target.read_text(), expected)
            self.assertEqual(self.leftovers(), [])

    def test_an_interrupt_never_leaves_the_process_umask_changed(self):
        # The old code read the umask by setting it to 0 and back; a SIGINT in
        # between left it 0 for every later file. Now the umask is never touched.
        previous_handler = signal.signal(signal.SIGINT, self.server._on_sigint)
        self.addCleanup(signal.signal, signal.SIGINT, previous_handler)
        previous_mask = os.umask(0o077)
        self.addCleanup(os.umask, previous_mask)
        real_umask = os.umask

        def interrupting(mask):
            old = real_umask(mask)
            if mask == 0:
                os.kill(os.getpid(), signal.SIGINT)
            return old

        os.umask = interrupting
        self.addCleanup(setattr, os, "umask", real_umask)
        first = f2_shell.run(self.server, "write_file('first.txt', 'a')")
        self.assertEqual(first["outcome"], {"kind": "ok"})
        second = f2_shell.run(self.server, "write_file('second.txt', 'b')")
        self.assertEqual(second["outcome"], {"kind": "ok"})
        os.umask = real_umask
        self.assertEqual(real_umask(0o077), 0o077)
        self.assertEqual(mode_of(self.root / "first.txt"), 0o600)
        self.assertEqual(mode_of(self.root / "second.txt"), 0o600)


if __name__ == "__main__":
    unittest.main()
