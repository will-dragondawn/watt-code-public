"""F2.5 AC-5 unit: every command is in commands.log; files never pile up."""

import gc
import os
import re
import shutil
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


def until(predicate, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class F25Ac5LogsUnit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="f25-ac5-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.server = f2_shell.server(str(self.root))
        self.ns = self.server.cell.namespace
        self.runtime_dir = Path(self.server.commands_log.path).parent

    def run_cell(self, code: str) -> dict:
        result = self.server.cell.run(code, FIRST, 2048)
        self.assertEqual(result["outcome"], {"kind": "ok"}, result)
        return result

    def log_lines(self) -> list[str]:
        return Path(self.server.commands_log.path).read_text().splitlines()

    def test_sh_commands_are_logged_and_create_no_other_files(self):
        self.run_cell("sh('echo warm')")
        before = sorted(os.listdir(self.runtime_dir))
        self.run_cell("for i in range(200):\n    sh(f'echo line{i}; echo e{i} >&2')")
        self.assertEqual(sorted(os.listdir(self.runtime_dir)), before)
        lines = self.log_lines()
        starts = [
            line for line in lines if " start cwd=" in line and "$ echo line" in line
        ]
        ends = [
            line
            for line in lines
            if re.search(r" cm1_\S+ " + FIRST + r" end exit=0 ", line)
        ]
        self.assertEqual((len(starts), len(ends)), (200, 201))
        self.assertTrue(any(line.endswith("out| line199") for line in lines))
        self.assertTrue(any(line.endswith("err| e199") for line in lines))
        self.assertTrue(
            all(re.match(r"\S+ (cm1_|jb1_)\S+ (ex1_\S+|-) ", line) for line in lines)
        )

    def test_a_job_is_logged_with_its_purpose_and_end(self):
        self.run_cell("job = sh_bg('echo hi', purpose='say hi')")
        job = self.ns["job"]
        self.assertTrue(
            until(
                lambda: any(
                    f"{job.id} {FIRST} end exit=0" in line for line in self.log_lines()
                )
            )
        )
        lines = [line for line in self.log_lines() if job.id in line]
        self.assertIn("purpose=say hi $ echo hi", lines[0])
        self.assertTrue(any(line.endswith("out| hi") for line in lines))

    def test_job_files_go_once_the_job_ended_and_is_unreferenced(self):
        self.run_cell(
            "kept = [sh_bg('echo keep', purpose='k')]\ngone = sh_bg('echo gone', purpose='g')"
        )
        kept = self.ns["kept"][0]
        self.assertTrue(
            until(
                lambda: (
                    kept.returncode is not None
                    and self.ns["gone"].returncode is not None
                )
            )
        )
        gone_paths = [
            Path(self.ns["gone"].stdout_path),
            Path(self.ns["gone"].stderr_path),
        ]
        self.assertTrue(all(path.exists() for path in gone_paths))
        self.run_cell("del gone")
        gc.collect()
        self.assertTrue(until(lambda: not any(path.exists() for path in gone_paths)))
        self.assertTrue(Path(kept.stdout_path).exists())
        self.assertEqual(kept.stdout, "keep\n")

    def test_a_job_file_stops_at_the_cap_and_says_so(self):
        original = runtime_jobs.JOB_FILE_LIMIT
        runtime_jobs.JOB_FILE_LIMIT = 1000
        self.addCleanup(setattr, runtime_jobs, "JOB_FILE_LIMIT", original)
        self.run_cell(
            "job = sh_bg('head -c 5000 /dev/zero | tr \"\\\\0\" a; echo; echo after', purpose='big')"
        )
        job = self.ns["job"]
        self.assertTrue(until(lambda: job.returncode == 0))
        self.assertTrue(
            until(
                lambda: any("note job file capped" in line for line in self.log_lines())
            )
        )
        self.assertEqual(os.path.getsize(job.stdout_path), 1000)
        self.assertTrue(any(line.endswith("out| after") for line in self.log_lines()))

    def test_commands_log_rotates_and_keeps_two_files(self):
        original = commands_log.ROTATE_BYTES
        commands_log.ROTATE_BYTES = 4000
        self.addCleanup(setattr, commands_log, "ROTATE_BYTES", original)
        self.run_cell("for i in range(100):\n    sh(f'echo {i}')")
        names = sorted(
            name
            for name in os.listdir(self.runtime_dir)
            if name.startswith("commands.log")
        )
        self.assertEqual(names, ["commands.log", "commands.log.1"])
        self.assertLessEqual(os.path.getsize(self.server.commands_log.path), 4000)

    def test_output_without_newlines_is_logged_in_segments(self):
        for name, value in (("ROTATE_BYTES", 4000), ("LINE_LIMIT_BYTES", 1000)):
            self.addCleanup(setattr, commands_log, name, getattr(commands_log, name))
            setattr(commands_log, name, value)
        # 20 000 bytes with no newline, the last character multi-byte.
        self.run_cell(
            'r = sh(\'head -c 19998 /dev/zero | tr "\\\\0" a; printf "\\\\303\\\\251"\')'
        )
        self.assertEqual(self.ns["r"].returncode, 0)
        out = [line for line in self.log_lines() if " out| " in line]
        # Older segments rotated away; what is on disk is capped segments of one command.
        self.assertTrue(out)
        self.assertTrue(
            all(len(line.split(" out| ", 1)[1].encode()) <= 1000 for line in out)
        )
        self.assertEqual(len({line.split()[1] for line in out}), 1)
        self.assertTrue(out[-1].endswith("é"))
        self.assertLessEqual(os.path.getsize(self.server.commands_log.path), 4000)


if __name__ == "__main__":
    unittest.main()
