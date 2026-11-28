"""F2.5 AC-1 unit: sh_bg returns at once; the job's lifecycle is plain and observable."""

import os
import shutil
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402

commands_log = f2_shell.commands_log
runtime_jobs = f2_shell.jobs

FIRST = "ex1_11111111-1111-4111-8111-111111111111"


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def until(predicate, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def read_pid(path: Path) -> int:
    assert until(lambda: path.exists() and path.read_text().strip() != ""), path
    return int(path.read_text().strip())


class F25Ac1JobsUnit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="f25-ac1-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.server = f2_shell.server(str(self.root))
        self.ns = self.server.cell.namespace

    def run_cell(self, code: str) -> dict:
        return self.server.cell.run(code, FIRST, 2048)

    def ended(self) -> list[dict]:
        with self.server._ended_lock:
            return list(self.server._ended_jobs)

    def test_returns_at_once_then_returncode_goes_from_none_to_the_exit_code(self):
        started = time.monotonic()
        result = self.run_cell(
            "job = sh_bg('sleep 1; echo done; echo oops >&2; exit 3', purpose='t')"
        )
        self.assertEqual(result["outcome"], {"kind": "ok"})
        self.assertLess(time.monotonic() - started, 1.0)
        job = self.ns["job"]
        self.assertIsNone(job.returncode)
        self.assertTrue(job.id.startswith("jb1_"))
        self.assertEqual(
            (job.args, job.purpose), ("sleep 1; echo done; echo oops >&2; exit 3", "t")
        )
        self.assertTrue(until(lambda: job.returncode is not None))
        self.assertEqual(job.returncode, 3)
        self.assertEqual((job.stdout, job.stderr), ("done\n", "oops\n"))
        self.assertEqual(job.stdout, job.stdout)
        self.assertTrue(
            until(lambda: self.ended() == [{"jobId": job.id, "cause": "finished"}])
        )

    def test_a_grandchild_holding_the_pipe_does_not_delay_returncode(self):
        self.run_cell("job = sh_bg('sleep 30 & echo $! > child.pid', purpose='t')")
        job = self.ns["job"]
        self.assertTrue(until(lambda: job.returncode is not None, 3))
        os.kill(read_pid(self.root / "child.pid"), signal.SIGKILL)

    def test_a_silent_grandchild_does_not_delay_the_end(self):
        started = time.monotonic()
        self.run_cell("job = sh_bg('sleep 30 & echo $! > child.pid', purpose='t')")
        self.assertTrue(until(lambda: self.ended() != [], 3))
        self.assertLess(time.monotonic() - started, 1.0)
        os.kill(read_pid(self.root / "child.pid"), signal.SIGKILL)

    def test_the_end_waits_for_slowly_written_output(self):
        class SlowWriter(commands_log.LineWriter):
            def feed(self, data: bytes) -> None:
                time.sleep(1.5)  # a slow disk: longer than any fixed short grace
                super().feed(data)

        original = runtime_jobs.LineWriter
        runtime_jobs.LineWriter = SlowWriter
        self.addCleanup(setattr, runtime_jobs, "LineWriter", original)
        self.run_cell("job = sh_bg('echo first; echo second', purpose='t')")
        job_id = self.ns["job"].id
        self.assertTrue(until(lambda: self.ended() != []))
        lines = [
            line
            for line in Path(self.server.commands_log.path).read_text().splitlines()
            if f" {job_id} " in line
        ]
        events = [line.split(" ", 3)[3] for line in lines]
        # When the notice is due, the output is already in the log, before the end line.
        self.assertEqual(events[1:3], ["out| first", "out| second"])
        self.assertTrue(events[3].startswith("end exit=0 "))

    def test_past_the_wait_limit_a_chunk_already_read_is_still_written(self):
        class StuckWriter(commands_log.LineWriter):
            def feed(self, data: bytes) -> None:
                time.sleep(1.5)  # writing out blocks past the wait limit
                super().feed(data)

        for name, value in (
            ("LineWriter", StuckWriter),
            ("READER_WAIT_LIMIT_SECONDS", 0.3),
        ):
            self.addCleanup(setattr, runtime_jobs, name, getattr(runtime_jobs, name))
            setattr(runtime_jobs, name, value)
        self.run_cell("job = sh_bg('echo hello', purpose='t')")
        self.assertTrue(until(lambda: self.ended() != []))
        self.assertEqual(self.ns["job"].stdout, "hello\n")

    def test_an_unfinished_last_line_is_logged_before_the_end(self):
        # bash exits at once; a short-lived descendant keeps the pipe open, silent.
        self.run_cell("job = sh_bg('printf hello; sleep 1 &', purpose='t')")
        job_id = self.ns["job"].id
        self.assertTrue(until(lambda: self.ended() != []))
        events = [
            line.split(" ", 3)[3]
            for line in Path(self.server.commands_log.path).read_text().splitlines()
            if f" {job_id} " in line
        ]
        self.assertEqual(events[1], "out| hello")
        self.assertTrue(events[2].startswith("end exit=0 "))

    def test_kill_ends_the_whole_group_and_sends_no_notice(self):
        self.run_cell(
            "job = sh_bg('sleep 600 & echo $! > child.pid; echo $$ > bash.pid; wait', purpose='t')"
        )
        pids = [read_pid(self.root / "bash.pid"), read_pid(self.root / "child.pid")]
        self.run_cell("job.kill()")
        self.assertTrue(until(lambda: not any(alive(pid) for pid in pids)))
        self.assertIsNotNone(self.ns["job"].returncode)
        time.sleep(0.2)
        self.assertEqual(self.ended(), [])
        self.run_cell("job.kill()")  # a no-op once ended

    def test_jobs_lists_only_running_jobs(self):
        self.run_cell(
            "a = sh_bg('sleep 600', purpose='long')\nb = sh_bg('true', purpose='short')"
        )
        self.assertTrue(until(lambda: self.ns["b"].returncode is not None))
        self.run_cell("running = jobs()")
        self.assertEqual([job.id for job in self.ns["running"]], [self.ns["a"].id])
        self.run_cell("a.kill()")
        self.run_cell("running = jobs()")
        self.assertEqual(self.ns["running"], [])

    def test_a_host_stop_ends_it_with_cause_stopped(self):
        self.run_cell("job = sh_bg('sleep 600', purpose='t')")
        self.assertTrue(runtime_jobs.kill_job(self.ns["job"].id))
        self.assertTrue(
            until(
                lambda: (
                    self.ended() == [{"jobId": self.ns["job"].id, "cause": "stopped"}]
                )
            )
        )
        self.assertFalse(runtime_jobs.kill_job(self.ns["job"].id))

    def test_purpose_is_required_and_model_visible(self):
        cases = {
            "sh_bg('true')": "purpose",
            "sh_bg('true', purpose=3)": "sh_bg(purpose=...) must be a str",
            "sh_bg('true', purpose='  ')": "must not be empty",
            "sh_bg(['ls'], purpose='t')": "sh_bg(command) must be a str",
        }
        for code, text in cases.items():
            outcome = self.run_cell(code)["outcome"]
            self.assertEqual(outcome["kind"], "model_error", code)
            self.assertIn(text, outcome["traceback"], code)

    def test_an_interrupted_cell_leaves_its_job_running(self):
        outcome = self.run_cell(
            "job = sh_bg('sleep 2; echo ok', purpose='t')\nraise KeyboardInterrupt"
        )["outcome"]
        self.assertEqual(outcome, {"kind": "interrupted"})
        job = self.ns["job"]
        self.assertIsNone(job.returncode)
        self.assertTrue(until(lambda: job.returncode == 0))
        self.assertEqual(job.stdout, "ok\n")

    def test_same_environment_and_cwd_rules_as_sh(self):
        (self.root / "sub").mkdir()
        self.run_cell(
            "job = sh_bg('pwd -P; echo \"$TERM|$PAGER\"; read x; echo $?', purpose='t', cwd='sub')"
        )
        job = self.ns["job"]
        self.assertTrue(until(lambda: job.returncode is not None))
        self.assertEqual(job.stdout, f"{self.root / 'sub'}\ndumb|cat\n1\n")

    def test_help_text_is_the_fixed_text(self):
        self.assertEqual(self.ns["sh_bg"].__doc__, runtime_jobs.SH_BG_DOC)


if __name__ == "__main__":
    unittest.main()
