"""The page polls /api/runs every few seconds: an attempt whose files are unchanged is not read again."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from watt_bench import metrics, server, worker  # noqa: E402


class AttemptCache(unittest.TestCase):
    def setUp(self):
        self.run = Path(tempfile.mkdtemp(prefix="run-"))
        self.addCleanup(shutil.rmtree, self.run, ignore_errors=True)
        self.folder = self.run / "results" / "i1" / "x" / "1"
        worker.crashed_before_start(
            self.folder, {"id": "i1", "repo": "o/r"}, "x", 0, "no /connect"
        )

    def reads(self) -> int:
        with mock.patch.object(metrics, "rows", wraps=metrics.rows) as rows:
            found = server.attempts(self.run)
        self.assertEqual(len(found), 1)
        return rows.call_count

    def test_unchanged_files_are_not_read_again_and_a_change_is(self):
        self.assertEqual(self.reads(), 1)
        self.assertEqual(self.reads(), 0)
        attempt = self.folder / "attempt.json"
        stat = attempt.stat()
        os.utime(attempt, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        self.assertEqual(self.reads(), 1)

    def test_a_caller_changing_a_record_does_not_change_the_next_read(self):
        server.attempts(self.run)[0]["ending"] = "changed"
        self.assertEqual(server.attempts(self.run)[0]["ending"], "crashed")


if __name__ == "__main__":
    unittest.main()
