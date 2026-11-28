"""F6.3 AC-5 unit: control protocol v4 and the job history format.

A job summary has a kind; a job may end with cause "timeout"; the host refuses
unknown kinds, causes and endings, reads history lines without a kind as
command jobs, and treats a runtime speaking the previous version as unreachable.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
sys.path.insert(0, str(ROOT / "packages" / "runtime" / "tests" / "development" / "unit"))  # fmt: skip
import test_server_protocol as protocol  # noqa: E402

RUNTIME = "rt1_12345678-1234-4123-8123-123456789abc"
JOB = "jb1_87654321-4321-4123-8123-123456789abc"
CALL = "jb1_11111111-1111-4111-8111-111111111111"
OLD = "jb1_22222222-2222-4222-8222-222222222222"


class F63Ac5RuntimeProtocolUnit(protocol.RuntimeCase):
    def execute(self, client, code: str) -> dict:
        return client.request("execute", executionId=protocol.execution_id(), code=code)

    def start_both(self, client) -> tuple[str, str]:
        reply = self.execute(
            client,
            "import asyncio\n"
            "async def nap():\n"
            "    await asyncio.sleep(600)\n"
            "job = sh_bg('sleep 600', purpose='a command')\n"
            "call = svc_bg(nap(), purpose='a call')\n"
            "show_to_llm(job.id + ' ' + call.id, size=128)",
        )
        job_id, call_id = reply["result"]["outputs"][0]["text"].split()[-2:]
        return job_id, call_id

    def test_status_lists_both_kinds_in_start_order(self):
        client = self.handshaken()
        job_id, call_id = self.start_both(client)
        command, call = client.request("status")["jobs"]
        self.assertEqual(
            set(command),
            {"id", "kind", "args", "purpose", "startedAt", "stdoutPath", "stderrPath"},
        )
        self.assertEqual(
            (command["id"], command["kind"], command["args"]),
            (job_id, "command", "sleep 600"),
        )
        self.assertEqual(
            call,
            {
                "id": call_id,
                "kind": "call",
                "args": "nap",
                "purpose": "a call",
                "startedAt": call["startedAt"],
                "cancelling": False,
            },
        )
        for one in (job_id, call_id):
            self.assertEqual(client.request("kill_job", jobId=one)["type"], "ok")

    def test_kill_job_stops_either_kind_and_refuses_an_unknown_id(self):
        client = self.handshaken()
        job_id, call_id = self.start_both(client)
        for one in (call_id, job_id):
            self.assertEqual(client.request("kill_job", jobId=one)["type"], "ok")
            event = client.wait_for(
                lambda frame, one=one: frame.get("jobId") == one, "the job_ended event"
            )
            self.assertEqual((event["type"], event["cause"]), ("job_ended", "stopped"))
        self.assertEqual(client.request("status")["jobs"], [])
        for one in (call_id, job_id):
            refused = client.request("kill_job", jobId=one)
            self.assertEqual((refused["type"], refused["code"]), ("error", "UNKNOWN_JOB"))  # fmt: skip
        reply = self.execute(client, "show_to_llm(str(call.cancelled()), size=16)")
        self.assertIn("True", reply["result"]["outputs"][0]["text"])

    def test_a_cancelled_call_reports_cancelling_until_it_ends(self):
        client = self.handshaken()
        self.execute(
            client,
            "import asyncio\n"
            "async def stubborn():\n"
            "    try:\n"
            "        await asyncio.sleep(600)\n"
            "    except asyncio.CancelledError:\n"
            "        await asyncio.sleep(1.0)\n"
            "call = svc_bg(stubborn(), purpose='p')\n"
            "import time; time.sleep(0.2)\n"
            "call.cancel()",
        )
        (job,) = client.request("status")["jobs"]
        self.assertEqual((job["kind"], job["cancelling"]), ("call", True))

    def test_a_timed_out_job_and_call_send_cause_timeout(self):
        client = self.handshaken()
        reply = self.execute(
            client,
            "import asyncio\n"
            "job = sh_bg('sleep 600', purpose='p', timeout=0.3)\n"
            "call = svc_bg(asyncio.sleep(600), purpose='p', timeout=0.3)\n"
            "show_to_llm(job.id + ' ' + call.id, size=128)",
        )
        ids = set(reply["result"]["outputs"][0]["text"].split()[-2:])
        seen = {}
        for _ in ids:
            event = client.wait_for(
                lambda frame: (
                    frame.get("type") == "job_ended" and frame["jobId"] not in seen
                ),
                "a job_ended event",
            )
            seen[event["jobId"]] = event["cause"]
        self.assertEqual(seen, dict.fromkeys(ids, "timeout"))
        self.assertEqual(
            sorted(client.request("status")["ended"], key=lambda item: item["jobId"]),
            sorted(
                ({"jobId": one, "cause": "timeout"} for one in ids),
                key=lambda item: item["jobId"],
            ),
        )

    def test_the_previous_protocol_version_is_refused(self):
        client = self.connect()
        client.send_frame(
            {"v": 3, "requestId": "r1", "runtimeId": self.runtime.id, "type": "hello"}
        )
        self.assert_rejected(client, "VERSION_UNSUPPORTED")


SCRIPT = r"""
const [dist, dir, runtimeId, jobId, callId, oldId] = process.argv.slice(1)
const p = await import(dist + '/runtime-protocol.js')
const history = await import(dist + '/job-history.js')
const notice = await import(dist + '/job-notice.js')
const { writeFileSync, mkdirSync } = await import('node:fs')
const attempt = fn => { try { return { ok: fn() } } catch (error) { return { error: error.message } } }
const command = { id: jobId, kind: 'command', args: 'sleep 1', purpose: 't', startedAt: 'now', stdoutPath: '/a', stderrPath: '/b' }
const call = { id: callId, kind: 'call', args: 'ask', purpose: 't', startedAt: 'now', cancelling: false }
const { kind: _kind, ...withoutKind } = command
const { cancelling: _cancelling, ...withoutCancelling } = call
const event = cause => ({ v: 7, requestId: null, runtimeId, type: 'job_ended', jobId, cause })
const commandRecord = { id: jobId, args: 'sleep 1', purpose: 't', cwd: '/w', executionId: null, startedAt: 'a', endedAt: 'b', ending: 'timeout', returncode: -15 }
const callRecord = { kind: 'call', id: callId, args: 'ask', purpose: 't', executionId: null, startedAt: 'a', endedAt: 'b', ending: 'raised' }
const page = jobs => ({ v: 2, ok: true, value: { jobs, nextCursor: null } })
const index = lines => {
  const at = dir + '/' + Math.random().toString(36).slice(2)
  mkdirSync(at)
  writeFileSync(at + '/jobs.jsonl', lines.map(line => JSON.stringify({ v: 1, ...line })).join('\n') + '\n')
  return attempt(() => history.readJobHistory(at, null).jobs)
}
const startCommand = { event: 'start', id: oldId, args: 'make', purpose: 'old', cwd: '/w', executionId: null, startedAt: 'a' }
const startCall = { event: 'start', kind: 'call', id: callId, args: 'ask', purpose: 'new', executionId: null, startedAt: 'b' }
console.log(JSON.stringify({
  version: p.RUNTIME_PROTOCOL_VERSION,
  command: attempt(() => p.parseJobSummary(command)),
  call: attempt(() => p.parseJobSummary(call)),
  summaryUnknownKind: attempt(() => p.parseJobSummary({ ...command, kind: 'thread' })),
  summaryNoKind: attempt(() => p.parseJobSummary(withoutKind)),
  summaryMissingField: attempt(() => p.parseJobSummary(withoutCancelling)),
  summaryCallWithPaths: attempt(() => p.parseJobSummary({ ...call, stdoutPath: '/a', stderrPath: '/b' })),
  summaryCommandWithCancelling: attempt(() => p.parseJobSummary({ ...command, cancelling: false })),
  summaryCancellingNotBoolean: attempt(() => p.parseJobSummary({ ...call, cancelling: 'no' })),
  eventTimeout: attempt(() => p.parseEventFrame(event('timeout'), runtimeId)),
  eventUnknownCause: attempt(() => p.parseEventFrame(event('expired'), runtimeId)),
  eventPreviousVersion: attempt(() => p.parseEventFrame({ ...event('finished'), v: 3 }, runtimeId)),
  responsePreviousVersion: attempt(() => p.parseResponseFrame({ v: 3, requestId: 'r', runtimeId, type: 'ok' }, 'r', runtimeId)),
  statusTimeout: attempt(() => p.parseStatus({ state: 'idle', executionId: null, processGroupId: 7, jobs: [command, call], ended: [{ jobId, cause: 'timeout' }] })),
  texts: ['finished', 'stopped', 'timeout'].map(cause => notice.jobNoticeText(notice.jobNotice(jobId, cause))),
  rendered: ['finished', 'stopped', 'timeout'].map(cause => notice.renderJobNotice(notice.jobNotice(jobId, cause))),
  recordReply: attempt(() => p.parseManagementReply(page([commandRecord, callRecord]))),
  recordUnknownKind: attempt(() => p.parseManagementReply(page([{ ...callRecord, kind: 'thread' }]))),
  recordCallWithCwd: attempt(() => p.parseManagementReply(page([{ ...callRecord, cwd: '/w' }]))),
  recordCallMissingField: attempt(() => p.parseManagementReply(page([{ kind: 'call', id: callId, args: 'ask', purpose: 't', executionId: null, startedAt: 'a', endedAt: 'b' }]))),
  recordCallCommandEnding: attempt(() => p.parseManagementReply(page([{ ...callRecord, ending: 'exit' }]))),
  recordCommandCallEnding: attempt(() => p.parseManagementReply(page([{ ...commandRecord, ending: 'returned' }]))),
  mixed: index([
    startCommand,
    startCall,
    { event: 'end', id: oldId, ending: 'exit', returncode: 0, endedAt: 'c' },
    { event: 'end', id: callId, ending: 'cancelled', endedAt: 'd' },
    { event: 'start', id: jobId, args: 'sleep 9', purpose: 'limited', cwd: '/w', executionId: null, startedAt: 'e' },
    { event: 'end', id: jobId, ending: 'timeout', returncode: -15, endedAt: 'f' },
  ]),
  indexUnknownKind: index([{ ...startCall, kind: 'thread' }]),
  indexCallWithCommandEnding: index([startCall, { event: 'end', id: callId, ending: 'killed', endedAt: 'd' }]),
  indexCommandWithCallEnding: index([startCommand, { event: 'end', id: oldId, ending: 'returned', endedAt: 'd' }]),
}))
"""


@unittest.skipUnless(
    (DIST / "runtime-protocol.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class F63Ac5HostProtocolUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = tempfile.mkdtemp(prefix="f63-ac5-")
        cls.addClassCleanup(shutil.rmtree, root, ignore_errors=True)
        completed = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                DIST.as_uri(),
                root,
                RUNTIME,
                JOB,
                CALL,
                OLD,
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.r = json.loads(completed.stdout)

    def assert_refused(self, *names: str) -> None:
        for name in names:
            self.assertIn("error", self.r[name], name)

    def test_the_protocol_version_moved_on_and_three_is_refused(self):
        # service-relay moved it from 4 to 5, image-context to 6.
        self.assertEqual(self.r["version"], 7)
        self.assert_refused("eventPreviousVersion", "responsePreviousVersion")

    def test_a_job_summary_has_one_of_two_shapes(self):
        self.assertEqual(self.r["command"]["ok"]["kind"], "command")
        self.assertEqual(
            self.r["call"]["ok"],
            {
                "id": CALL,
                "kind": "call",
                "args": "ask",
                "purpose": "t",
                "startedAt": "now",
                "cancelling": False,
            },
        )
        self.assert_refused(
            "summaryUnknownKind",
            "summaryNoKind",
            "summaryMissingField",
            "summaryCallWithPaths",
            "summaryCommandWithCancelling",
            "summaryCancellingNotBoolean",
        )

    def test_cause_timeout_is_accepted_and_an_unknown_cause_refused(self):
        self.assertEqual(self.r["eventTimeout"]["ok"]["cause"], "timeout")
        self.assertEqual(
            self.r["statusTimeout"]["ok"]["ended"], [{"jobId": JOB, "cause": "timeout"}]
        )
        self.assert_refused("eventUnknownCause")

    def test_the_three_notice_sentences(self):
        self.assertEqual(
            self.r["texts"],
            [
                f"Background job {JOB} has ended.",
                f"Background job {JOB} was stopped by the user.",
                f"Background job {JOB} timed out and was stopped.",
            ],
        )

    def test_notices_of_the_two_older_causes_are_written_as_before(self):
        # The session-log form F2.5 wrote: header, strict JSON with v 1, the sentence.
        notice_id = "jn1_" + JOB[len("jb1_") :]
        for cause, rendered, text in zip(
            ("finished", "stopped", "timeout"), self.r["rendered"], self.r["texts"]
        ):
            header, body, sentence = rendered.split("\n")
            self.assertEqual(header, "WATT_CODE_JOB_NOTICE_V1")
            self.assertEqual(
                json.loads(body),
                {"v": 1, "id": notice_id, "jobId": JOB, "cause": cause},
            )
            self.assertEqual(sentence, text)

    def test_a_history_record_has_one_of_two_shapes(self):
        command, call = self.r["recordReply"]["ok"]["value"]["jobs"]
        self.assertNotIn("kind", command)
        self.assertEqual((command["ending"], call["kind"], call["ending"]), ("timeout", "call", "raised"))  # fmt: skip
        self.assert_refused(
            "recordUnknownKind",
            "recordCallWithCwd",
            "recordCallMissingField",
            "recordCallCommandEnding",
            "recordCommandCallEnding",
        )

    def test_an_index_with_both_kinds_is_read_whole_and_old_lines_are_commands(self):
        limited, call, old = self.r["mixed"]["ok"]  # newest start first
        self.assertEqual(
            old,
            {
                "id": OLD,
                "args": "make",
                "purpose": "old",
                "cwd": "/w",
                "executionId": None,
                "startedAt": "a",
                "endedAt": "c",
                "ending": "exit",
                "returncode": 0,
            },
        )
        self.assertEqual(
            call,
            {
                "kind": "call",
                "id": CALL,
                "args": "ask",
                "purpose": "new",
                "executionId": None,
                "startedAt": "b",
                "endedAt": "d",
                "ending": "cancelled",
            },
        )
        self.assertEqual((limited["ending"], limited["returncode"]), ("timeout", -15))
        self.assert_refused(
            "indexUnknownKind",
            "indexCallWithCommandEnding",
            "indexCommandWithCallEnding",
        )


if __name__ == "__main__":
    unittest.main()
