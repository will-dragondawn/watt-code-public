"""F2.5 AC-3 unit: control protocol v2 on a real runtime process.

status carries running jobs and unacknowledged ends; a job that ends sends a
job_ended event to every handshaken connection; kill_job is the user's stop
(cause "stopped"); ack_job_notices clears ends; v1 frames are refused.
"""

import sys
import time
import unittest
from pathlib import Path

PARALLEL = True

PROTOCOL_TESTS = (
    Path(__file__).resolve().parents[3]
    / "packages"
    / "runtime"
    / "tests"
    / "development"
    / "unit"
)
sys.path.insert(0, str(PROTOCOL_TESTS))
import test_server_protocol as protocol  # noqa: E402


class F25Ac3ProtocolUnit(protocol.RuntimeCase):
    def start_job(self, client, command: str, purpose: str = "t") -> str:
        code = f"job = sh_bg({command!r}, purpose={purpose!r})\nshow_to_llm(job.id, size=64)"
        reply = client.request(
            "execute", executionId=protocol.execution_id(), code=code
        )
        return reply["result"]["outputs"][0]["text"].split()[-1]

    def test_status_lists_running_jobs_with_their_files(self):
        client = self.handshaken()
        job_id = self.start_job(client, "sleep 600", "long one")
        status = client.request("status")
        (job,) = status["jobs"]
        self.assertEqual(
            set(job),
            {"id", "kind", "args", "purpose", "startedAt", "stdoutPath", "stderrPath"},
        )
        self.assertEqual(
            (job["id"], job["args"], job["purpose"]), (job_id, "sleep 600", "long one")
        )
        self.assertTrue(job["stdoutPath"].endswith(f"jobs/{job_id}.stdout"))
        self.assertEqual(status["ended"], [])
        self.assertEqual(client.request("kill_job", jobId=job_id)["type"], "ok")

    def test_an_ended_job_sends_an_event_to_every_connection_and_waits_for_ack(self):
        first, second = self.handshaken(), self.handshaken()
        job_id = self.start_job(first, "true")
        for client in (first, second):
            event = client.wait_for(
                lambda frame: frame.get("type") == "job_ended", "the job_ended event"
            )
            self.assertEqual(
                event,
                {
                    "v": 7,
                    "requestId": None,
                    "runtimeId": self.runtime.id,
                    "type": "job_ended",
                    "jobId": job_id,
                    "cause": "finished",
                },
            )
        self.assertEqual(
            first.request("status")["ended"], [{"jobId": job_id, "cause": "finished"}]
        )
        self.assertEqual(
            first.request("ack_job_notices", jobIds=[job_id])["type"], "ok"
        )
        self.assertEqual(first.request("status")["ended"], [])

    def test_kill_job_is_a_user_stop_and_unknown_jobs_are_refused(self):
        client = self.handshaken()
        job_id = self.start_job(client, "sleep 600")
        self.assertEqual(client.request("kill_job", jobId=job_id)["type"], "ok")
        event = client.wait_for(
            lambda frame: frame.get("type") == "job_ended", "the job_ended event"
        )
        self.assertEqual(event["cause"], "stopped")
        self.assertEqual(client.request("status")["jobs"], [])
        refused = client.request("kill_job", jobId=job_id)
        self.assertEqual((refused["type"], refused["code"]), ("error", "UNKNOWN_JOB"))

    def test_a_slow_stop_does_not_hold_up_the_connection(self):
        client = self.handshaken()
        job_id = self.start_job(client, "trap '' TERM; echo ready; sleep 600")
        client.request(
            "execute",
            executionId=protocol.execution_id(),
            code="import time\nwhile 'ready' not in job.stdout: time.sleep(0.02)",
        )
        stop_id = client.frame("kill_job", jobId=job_id)
        # The job ignores SIGTERM, so the stop waits out the 3 s grace period;
        # status and execute on the same connection answer meanwhile.
        started = time.monotonic()
        self.assertEqual(client.request("status")["type"], "status")
        reply = client.request(
            "execute",
            executionId=protocol.execution_id(),
            code="show_to_llm('still here', size=16)",
        )
        self.assertIn("still here", reply["result"]["outputs"][0]["text"])
        self.assertLess(time.monotonic() - started, 1.5)
        stopped = client.expect(
            lambda frame: frame.get("requestId") == stop_id, "the kill_job reply"
        )
        self.assertEqual(stopped["type"], "ok")
        self.assertGreaterEqual(time.monotonic() - started, 2.5)

    def test_a_model_kill_sends_no_event(self):
        client = self.handshaken()
        self.start_job(client, "sleep 600")
        client.request(
            "execute", executionId=protocol.execution_id(), code="job.kill()"
        )
        time.sleep(0.3)
        self.assertEqual(client.request("status")["ended"], [])
        self.assertFalse(
            any(frame.get("type") == "job_ended" for frame in client.pending)
        )

    def test_malformed_job_ids_are_refused(self):
        client = self.handshaken()
        client.frame("kill_job", jobId="not-a-job")
        self.assert_rejected(client, "BAD_FRAME", closed=False)
        client.frame("ack_job_notices", jobIds=["jb1_x"])
        self.assert_rejected(client, "BAD_FRAME", closed=False)


if __name__ == "__main__":
    unittest.main()
