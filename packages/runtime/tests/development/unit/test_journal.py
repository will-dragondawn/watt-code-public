"""The runtime journal: record shape, rotation, chunking, capture and failures."""

import datetime
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

PARALLEL = True

RUNTIME = Path(__file__).resolve().parents[3] / "watt_code_runtime"
sys.path.insert(0, str(RUNTIME))
import journal as journal_module  # noqa: E402

RUNTIME_ID = "rt1_00000000-0000-4000-8000-000000000001"


class JournalTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.log_dir = Path(self._tmp.name)
        self.journal = journal_module.Journal(str(self.log_dir), RUNTIME_ID)
        self.addCleanup(self.journal.close)

    def records(self) -> list[dict]:
        path = self.log_dir / journal_module.CURRENT_NAME
        if not path.exists():
            return []
        return [
            json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
        ]

    def previous_records(self) -> list[dict]:
        path = self.log_dir / journal_module.PREVIOUS_NAME
        if not path.exists():
            return []
        return [
            json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
        ]

    def test_records_have_the_frozen_shape(self):
        self.journal.write(
            "stdout", "hello", "ex1_00000000-0000-4000-8000-000000000002"
        )
        self.journal.write("lifecycle", "idle", None)
        records = self.records()
        self.assertEqual(len(records), 2)
        self.assertEqual(
            set(records[0]),
            {"v", "time", "runtimeId", "executionId", "kind", "text"},
        )
        self.assertEqual(records[0]["v"], 1)
        self.assertEqual(records[0]["runtimeId"], RUNTIME_ID)
        self.assertEqual(
            records[0]["executionId"], "ex1_00000000-0000-4000-8000-000000000002"
        )
        self.assertEqual(records[0]["kind"], "stdout")
        self.assertEqual(records[0]["text"], "hello")
        self.assertIsNone(records[1]["executionId"])
        self.assertEqual(records[1]["kind"], "lifecycle")
        datetime.datetime.fromisoformat(records[0]["time"])

    def test_unknown_kind_is_refused(self):
        with self.assertRaises(ValueError):
            self.journal.write("trace", "x", None)

    def test_large_text_is_chunked_to_at_most_8kib(self):
        text = "汉" * 7000  # 21000 UTF-8 bytes
        self.journal.write("stdout", text, "ex1_a")
        records = self.records()
        self.assertGreater(len(records), 1)
        for record in records:
            self.assertLessEqual(
                len(record["text"].encode("utf-8")), journal_module.CHUNK_BYTES
            )
        self.assertEqual("".join(record["text"] for record in records), text)

    def test_rotation_keeps_two_files_and_loses_nothing(self):
        saved = journal_module.LOG_LIMIT_BYTES
        journal_module.LOG_LIMIT_BYTES = 2048
        self.addCleanup(setattr, journal_module, "LOG_LIMIT_BYTES", saved)
        written: list[str] = []

        def append() -> None:
            text = f"record-{len(written):02d} " + "x" * 400
            self.journal.write("stdout", text, "ex1_a")
            written.append(text)

        previous_path = self.log_dir / journal_module.PREVIOUS_NAME
        while not previous_path.exists():
            append()
        append()  # the first current-file record after the rotation
        names = {path.name for path in self.log_dir.iterdir()}
        self.assertEqual(
            names, {journal_module.PREVIOUS_NAME, journal_module.CURRENT_NAME}
        )
        previous = self.previous_records()
        current = self.records()
        self.assertGreater(len(previous), 0)
        self.assertGreater(len(current), 0)
        self.assertEqual([record["text"] for record in previous + current], written)
        for path in (previous_path, self.log_dir / journal_module.CURRENT_NAME):
            self.assertLessEqual(path.stat().st_size, journal_module.LOG_LIMIT_BYTES)

    def test_a_write_failure_is_raised_not_swallowed(self):
        self.journal.write("lifecycle", "before", None)
        self.journal._handle.close()
        with self.assertRaises(journal_module.JournalError):
            self.journal.write("lifecycle", "after", None)
        self.assertIsNotNone(self.journal.failure)

    def test_late_child_output_stays_with_its_own_execution(self):
        script = self.log_dir / "late_child.py"
        script.write_text(
            "import time\ntime.sleep(0.4)\nprint('late-line')\n", encoding="utf-8"
        )
        with self.journal.capture("ex1_a"):
            print("early-line")
            child = subprocess.Popen([sys.executable, str(script)])
        with self.journal.capture("ex1_b"):
            print("b-line")
        self.assertEqual(child.wait(timeout=15), 0)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not any(
            "late-line" in record["text"] for record in self.records()
        ):
            time.sleep(0.05)
        late = [record for record in self.records() if "late-line" in record["text"]]
        self.assertTrue(late, "the late child output never reached the journal")
        self.assertEqual({record["executionId"] for record in late}, {"ex1_a"})
        self.assertEqual(
            {
                record["executionId"]
                for record in self.records()
                if "early-line" in record["text"]
            },
            {"ex1_a"},
        )
        self.assertEqual(
            {
                record["executionId"]
                for record in self.records()
                if "b-line" in record["text"]
            },
            {"ex1_b"},
        )


if __name__ == "__main__":
    unittest.main()
