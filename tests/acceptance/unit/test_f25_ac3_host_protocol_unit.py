"""F2.5 AC-3 unit: the host parses the control protocol strictly (status jobs/ended, job_ended events)."""

import json
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
PROTOCOL = ROOT / "packages" / "dsh-plugin" / "dist" / "runtime-protocol.js"
RUNTIME = "rt1_12345678-1234-4123-8123-123456789abc"
JOB = "jb1_87654321-4321-4123-8123-123456789abc"

SCRIPT = r"""
const [path, runtimeId, jobId] = process.argv.slice(1)
const p = await import(path)
const attempt = fn => { try { return { ok: fn() } } catch (error) { return { error: error.message } } }
const job = { id: jobId, kind: 'command', args: 'sleep 1', purpose: 't', startedAt: 'now', stdoutPath: '/a', stderrPath: '/b' }
const status = { state: 'idle', executionId: null, processGroupId: 7, jobs: [job], ended: [{ jobId, cause: 'finished' }] }
const event = { v: 7, requestId: null, runtimeId, type: 'job_ended', jobId, cause: 'stopped' }
console.log(JSON.stringify({
  status: attempt(() => p.parseStatus(status)),
  statusExtra: attempt(() => p.parseStatus({ ...status, extra: 1 })),
  badCause: attempt(() => p.parseStatus({ ...status, ended: [{ jobId, cause: 'gone' }] })),
  event: attempt(() => p.parseEventFrame(event, runtimeId)),
  eventV1: attempt(() => p.parseEventFrame({ ...event, v: 1 }, runtimeId)),
  eventOtherRuntime: attempt(() => p.parseEventFrame({ ...event, runtimeId: 'rt1_00000000-0000-4000-8000-000000000000' }, runtimeId)),
  eventType: attempt(() => p.parseEventFrame({ ...event, type: 'other' }, runtimeId)),
  responseV1: attempt(() => p.parseResponseFrame({ v: 1, requestId: 'r', runtimeId, type: 'ok' }, 'r', runtimeId)),
  unknownJob: attempt(() => p.parseResponseFrame({ v: 7, requestId: 'r', runtimeId, type: 'error', code: 'UNKNOWN_JOB', message: 'm' }, 'r', runtimeId)),
  ...await (async () => {
    const n = await import(path.replace('runtime-protocol.js', 'job-notice.js'))
    const notice = n.jobNotice(jobId, 'stopped')
    return {
      noticeMessage: n.jobNoticeMessage(notice),
      oversized: attempt(() => n.renderJobNotice({ ...notice, jobId: 'jb1_' + 'x'.repeat(2000) })),
    }
  })(),
}))
"""


@unittest.skipUnless(
    PROTOCOL.is_file(), "plugin artifacts are missing; run scripts/build.py"
)
class F25Ac3HostProtocolUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                PROTOCOL.as_uri(),
                RUNTIME,
                JOB,
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        cls.r = json.loads(completed.stdout)

    def test_status_carries_jobs_and_ended(self):
        status = self.r["status"]["ok"]
        self.assertEqual(status["jobs"][0]["id"], JOB)
        self.assertEqual(status["ended"], [{"jobId": JOB, "cause": "finished"}])

    def test_unknown_fields_and_values_are_refused(self):
        self.assertIn("error", self.r["statusExtra"])
        self.assertIn("error", self.r["badCause"])

    def test_job_ended_events_are_strict(self):
        self.assertEqual(self.r["event"]["ok"]["cause"], "stopped")
        for key in ("eventV1", "eventOtherRuntime", "eventType", "responseV1"):
            self.assertIn("error", self.r[key], key)

    def test_a_stopped_notice_is_fixed_text_in_a_notice_row(self):
        message = self.r["noticeMessage"]
        sentence = f"Background job {JOB} was stopped by the user."
        self.assertEqual(message["id"], "jn1_" + JOB[4:])
        self.assertEqual(
            message["source"],
            {"kind": "watt-code-job-notice-v1", "form": "notice", "summary": sentence},
        )
        self.assertTrue(message["content"][0]["text"].endswith("\n" + sentence))

    def test_a_notice_over_1024_bytes_is_refused(self):
        self.assertIn("byte limit", self.r["oversized"]["error"])

    def test_unknown_job_is_a_known_error_code(self):
        self.assertEqual(self.r["unknownJob"]["ok"]["code"], "UNKNOWN_JOB")


if __name__ == "__main__":
    unittest.main()
