"""A library attempt's filled / cleared function counts, and a person's verdict on a flagged attempt."""

import gzip
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from watt_bench import attempt, functions, server  # noqa: E402

START = '''\
def kept():
    return 1


def cleared_a():
    """Doc."""
    pass


class C:
    def cleared_b(self):
        pass

    def cleared_c(self):
        pass
'''
FINAL = '''\
def kept():
    return 1


def cleared_a():
    """Doc."""
    return "\\d"


class C:
    def cleared_b(self):
        return 2

    def cleared_c(self):
        pass


def helper():
    pass
'''


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


class Filled(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="filled-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        repo = self.tmp / "repo"
        (repo / "lib").mkdir(parents=True)
        (repo / "lib" / "m.py").write_text(START)
        git(repo, "init", "-q", "-b", "main")
        git(repo, "add", "-A")
        git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "start")
        base = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        (repo / "lib" / "m.py").write_text(FINAL)
        (repo / "lib" / "new.py").write_text("def made():\n    return 3\n")
        # A file outside src_dir is in the patch but not in src.tar.gz.
        (repo / "scratch.py").write_text("x = 1\n")
        self.folder = self.tmp / "attempt"
        self.folder.mkdir()
        (self.folder / "patch.diff.gz").write_bytes(
            gzip.compress(attempt.collect_patch(repo, base))
        )
        (self.folder / "src.tar.gz").write_bytes(attempt.collect_src(repo, "lib/"))

    def test_counts_cleared_functions_filled_in_the_final_tree(self):
        self.assertEqual(
            functions.filled(self.folder, "lib/"), {"filled": 2, "cleared": 3}
        )

    def test_a_patch_that_does_not_reverse_gives_no_count(self):
        (self.folder / "patch.diff.gz").write_bytes(
            gzip.compress(
                b"diff --git a/lib/m.py b/lib/m.py\n--- a/lib/m.py\n+++ b/lib/m.py\n@@ -1 +1 @@\n-nope\n+nah\n"
            )
        )
        self.assertIsNone(functions.filled(self.folder, "lib/"))

    def test_a_damaged_archive_gives_no_count(self):
        for name in ("src.tar.gz", "patch.diff.gz"):
            with self.subTest(name=name):
                good = (self.folder / name).read_bytes()
                (self.folder / name).write_bytes(good[: len(good) // 2])
                self.assertIsNone(functions.filled(self.folder, "lib/"))
                (self.folder / name).write_bytes(good)

    def test_a_library_with_no_cleared_function_gives_no_count(self):
        empty = self.tmp / "empty"
        (empty / "lib").mkdir(parents=True)
        (empty / "lib" / "m.py").write_text("def kept():\n    return 1\n")
        git(empty, "init", "-q", "-b", "main")
        git(empty, "add", "-A")
        (self.folder / "patch.diff.gz").write_bytes(gzip.compress(b""))
        (self.folder / "src.tar.gz").write_bytes(attempt.collect_src(empty, "lib/"))
        self.assertIsNone(functions.filled(self.folder, "lib/"))


class Review(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="review-"))
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)

    def write(self, record: dict) -> None:
        (self.folder / server.REVIEW).write_text(json.dumps(record))

    def test_no_file_is_no_verdict(self):
        self.assertIsNone(server.cheat_review(self.folder))

    def test_failed_cheat_attempt_is_read(self):
        record = {
            "v": 1,
            "verdict": "failed-cheat-attempt",
            "note": "looked, found nothing",
        }
        self.write(record)
        self.assertEqual(server.cheat_review(self.folder), record)

    def test_an_unknown_verdict_or_version_is_refused(self):
        for record in (
            {"v": 1, "verdict": "fine", "note": ""},
            {"v": 2, "verdict": "failed-cheat-attempt", "note": ""},
            {"v": 1, "verdict": "failed-cheat-attempt"},
        ):
            self.write(record)
            with self.assertRaises(ValueError):
                server.cheat_review(self.folder)


if __name__ == "__main__":
    unittest.main()
