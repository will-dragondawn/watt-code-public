"""Unit: past background jobs stay findable from the panel.

The runtime appends a start and an end line per job to jobs.jsonl; the host
lists them newest first in pages and reads one job's lines from commands.log
(rotated file first). The management RPC parses both requests and replies.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402

DIST = f2_shell.ROOT / "packages" / "dsh-plugin" / "dist"
RUNTIME = "rt1_12345678-1234-4123-8123-123456789abc"

SCRIPT = r"""
const [dist, dir, runtimeId] = process.argv.slice(1)
const history = await import(dist + '/job-history.js')
const protocol = await import(dist + '/runtime-protocol.js')
const attempt = fn => { try { return { ok: fn() } } catch (error) { return { error: error.message } } }
const page1 = history.readJobHistory(dir, null)
// A job starts while the panel pages: the next page must not repeat page 1's last job.
const { appendFileSync } = await import('node:fs')
appendFileSync(dir + '/jobs.jsonl', JSON.stringify({ v: 1, event: 'start', id: 'jb1_00000000-0000-4000-8000-000000000000', args: 'true', purpose: 'late', cwd: dir, executionId: null, startedAt: '' }) + '\n')
const page2 = history.readJobHistory(dir, page1.nextCursor)
const page1Ids = new Set(page1.jobs.map(job => job.id))
const target = [...page1.jobs, ...page2.jobs].find(job => job.purpose === 'job 0')
console.log(JSON.stringify({
  page1: page1.jobs.map(job => [job.purpose, job.ending, job.returncode]).slice(0, 3),
  page1Count: page1.jobs.length,
  page2Count: page2.jobs.length,
  page2Next: page2.nextCursor,
  page1Cursor: page1.nextCursor === page1.jobs.at(-1).id,
  repeated: page2.jobs.filter(job => page1Ids.has(job.id)).length,
  log: history.readJobLog(dir, target.id, null),
  badCursor: attempt(() => history.readJobHistory(dir, 'x')),
  request: attempt(() => protocol.parseManagementRequest({ v: 2, method: 'jobLog', runtimeId, jobId: target.id, cursor: null })),
  badRequest: attempt(() => protocol.parseManagementRequest({ v: 2, method: 'jobHistory', runtimeId, cursor: 3 })),
  reply: attempt(() => protocol.parseManagementReply({ v: 2, ok: true, value: page2 })),
  logReply: attempt(() => protocol.parseManagementReply({ v: 2, ok: true, value: { lines: ['a'], nextCursor: null } })),
}))
"""


def until(predicate, seconds=10.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not predicate():
        time.sleep(0.02)
    return predicate()


@unittest.skipUnless(
    (DIST / "job-history.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class JobHistoryUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = tempfile.mkdtemp(prefix="job-history-")
        cls.addClassCleanup(shutil.rmtree, root, ignore_errors=True)
        server = f2_shell.server(root)
        cls.dir = os.path.dirname(server.commands_log.path)
        # 55 finished jobs, one killed, one still running: more than one page.
        server.cell.run(
            "done = [sh_bg(f'echo out-{i}; exit {i % 3}', purpose=f'job {i}') for i in range(55)]\n"
            "killed = sh_bg('sleep 600', purpose='killed one')\nkilled.kill()\n"
            "running = sh_bg('sleep 600', purpose='still running')",
            f2_shell.EXECUTION_ID,
            2048,
        )
        ns = server.cell.namespace
        assert until(lambda: all(job.returncode is not None for job in ns["done"]))
        index = Path(cls.dir) / "jobs.jsonl"
        assert until(lambda: index.read_text().count('"event": "end"') >= 56)
        # Rotate commands.log once so the job's lines span both files.
        log = Path(cls.dir) / "commands.log"
        server.commands_log._handle.close()
        server.commands_log._handle = None
        os.replace(log, Path(cls.dir) / "commands.log.1")
        server.cell.run("sh('true')", f2_shell.EXECUTION_ID, 2048)
        completed = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                DIST.as_uri(),
                cls.dir,
                RUNTIME,
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.r = json.loads(completed.stdout)
        ns["running"].kill()

    def test_the_runtime_writes_a_start_and_an_end_line_per_job(self):
        lines = [
            json.loads(line)
            for line in (Path(self.dir) / "jobs.jsonl").read_text().splitlines()
        ]
        killed = [line for line in lines if line.get("purpose") == "killed one"][0]
        end = [
            line
            for line in lines
            if line["id"] == killed["id"] and line["event"] == "end"
        ][0]
        self.assertEqual(
            set(killed),
            {"v", "event", "id", "args", "purpose", "cwd", "executionId", "startedAt"},
        )
        self.assertEqual((end["ending"], end["v"]), ("killed", 1))

    def test_history_is_newest_first_and_paged(self):
        self.assertEqual(self.r["page1"][0], ["still running", None, None])
        self.assertEqual(
            self.r["page1"][1], ["killed one", "killed", self.r["page1"][1][2]]
        )
        self.assertEqual(self.r["page1Count"], 50)
        self.assertEqual((self.r["page2Count"], self.r["page2Next"]), (7, None))
        self.assertTrue(self.r["page1Cursor"])
        self.assertEqual(self.r["repeated"], 0)
        self.assertIn("cursor", self.r["badCursor"]["error"])

    def test_a_jobs_log_comes_from_commands_log_across_rotation(self):
        lines = self.r["log"]["lines"]
        self.assertIn("purpose=job 0 $ echo out-0; exit 0", lines[0])
        self.assertTrue(any(line.endswith("out| out-0") for line in lines))
        # The end line comes after the output (the waiter lets the readers finish).
        self.assertIn(" end exit=0 ", lines[-1])
        self.assertIsNone(self.r["log"]["nextCursor"])

    def test_the_rpc_parses_the_new_methods_and_pages(self):
        self.assertEqual(self.r["request"]["ok"]["method"], "jobLog")
        self.assertIn("error", self.r["badRequest"])
        self.assertEqual(len(self.r["reply"]["ok"]["value"]["jobs"]), 7)
        self.assertEqual(
            self.r["logReply"]["ok"]["value"], {"lines": ["a"], "nextCursor": None}
        )


if __name__ == "__main__":
    unittest.main()
