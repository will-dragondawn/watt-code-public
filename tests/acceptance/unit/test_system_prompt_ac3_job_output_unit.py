"""system-prompt AC-3 unit: a Job's output is read through stdout / stderr, at any time."""

import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402


def until(predicate, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class SystemPromptAc3JobOutputUnit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="sp-ac3-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.server = f2_shell.server(str(self.root))
        # Jobs still running when the process exits can write into the runtime
        # directory after its removal; let every job end first.
        self.addCleanup(until, lambda: not f2_shell.jobs.running_jobs())
        self.ns = self.server.cell.namespace

    def ended(self) -> list[dict]:
        with self.server._ended_lock:
            return list(self.server._ended_jobs)

    def test_output_so_far_then_the_whole_output_after_the_end_notice(self):
        command = (
            "echo first; echo e1 >&2; "
            "while [ ! -e go ]; do sleep 0.05; done; "
            "echo second; echo e2 >&2"
        )
        job = self.ns["sh_bg"](command, purpose="two halves")
        self.assertTrue(until(lambda: job.stdout == "first\n" and job.stderr == "e1\n"))
        self.assertIsNone(job.returncode)
        self.assertIsInstance(job.stdout, str)
        self.assertIsInstance(job.stderr, str)
        # Reading consumes nothing: a second read gives the same text.
        self.assertEqual((job.stdout, job.stderr), ("first\n", "e1\n"))
        (self.root / "go").write_text("")
        # The end callback, not returncode: output is complete once it fired.
        self.assertTrue(
            until(lambda: self.ended() == [{"jobId": job.id, "cause": "finished"}])
        )
        self.assertEqual(job.stdout, "first\nsecond\n")
        self.assertEqual(job.stderr, "e1\ne2\n")
        self.assertEqual(job.returncode, 0)

    def test_output_is_gone(self):
        job = self.ns["sh_bg"]("true", purpose="p")
        self.assertFalse(hasattr(job, "output"))
        result = f2_shell.run(self.server, "j = sh_bg('true', purpose='p')\nj.output()")
        self.assertEqual(result["outcome"]["kind"], "model_error")
        self.assertIn("AttributeError", result["outcome"]["traceback"])

    def test_the_properties_cannot_be_assigned(self):
        job = self.ns["sh_bg"]("true", purpose="p")
        with self.assertRaises(AttributeError):
            job.stdout = "x"
        with self.assertRaises(AttributeError):
            job.stderr = "x"


if __name__ == "__main__":
    unittest.main()
