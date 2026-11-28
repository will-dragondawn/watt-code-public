"""F2.5 AC-2/AC-3 target-DSH: exits, and exactly one notice per ended job.

wait is refused without a running job and ends the turn with one; a job end
wakes an idle agent and is injected into a busy one without touching its
cell; two ends open one turn; a model kill sends nothing; an end during a
host restart is delivered once afterwards. Job output never reaches the
model. Uses MockAdapter only.
"""

import json
import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402

PACKAGE = f15_env.ROOT / "packages" / "dsh-plugin" / "dist"
WAIT_REJECTED = "No background job is running; continue the task or finish with complete or give_up."


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F25ExitsTargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f15_env.run_scenario("f25-exits")

    def test_wait_without_jobs_is_refused_and_the_turn_goes_on(self):
        self.assertEqual(self.r["rejected"], WAIT_REJECTED)

    def test_wait_with_a_job_ends_the_turn_without_steer(self):
        self.assertEqual(self.r["waited"], "the short sleep")
        self.assertEqual(self.r["turnOneRequests"], 3)
        self.assertFalse(self.r["turnOneSteered"])

    def test_the_job_end_wakes_the_agent_with_its_notice(self):
        self.assertIn(
            f"Background job {self.r['jobId']} has ended.", self.r["wakeRequest"]
        )
        self.assertEqual(self.r["afterWake"], "🔵 [INFO] 0")

    def test_the_notice_is_a_notice_row_not_a_user_message(self):
        (notice,) = self.r["notices"]
        self.assertEqual(notice["id"], "jn1_" + self.r["jobId"][4:])
        self.assertEqual(
            notice["source"],
            {
                "kind": "watt-code-job-notice-v1",
                "form": "notice",
                "summary": f"Background job {self.r['jobId']} has ended.",
            },
        )
        header, body, sentence = notice["text"].split("\n")
        self.assertEqual(header, "WATT_CODE_JOB_NOTICE_V1")
        self.assertEqual(
            json.loads(body),
            {"v": 1, "id": notice["id"], "jobId": self.r["jobId"], "cause": "finished"},
        )
        self.assertEqual(sentence, f"Background job {self.r['jobId']} has ended.")


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F25CompleteThenEndTargetDsh(unittest.TestCase):
    def test_complete_leaves_the_job_and_its_end_still_wakes(self):
        r = f15_env.run_scenario("f25-complete-then-end")
        self.assertEqual(r["afterComplete"], 2)
        self.assertEqual(r["collected"], "🔵 [INFO] finished\n")
        self.assertEqual(len(r["notices"]), 1)


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F25BusyTargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f15_env.run_scenario("f25-busy")

    def test_a_running_cell_is_not_interrupted_and_no_extra_turn_opens(self):
        self.assertEqual(self.r["cellResult"], "🔵 [INFO] slept")
        self.assertEqual(self.r["requests"], 3)

    def test_the_notice_and_the_user_interjection_arrive_at_the_next_step(self):
        self.assertIn("has ended.", self.r["thirdRequest"])
        self.assertIn("f25-user-interjection", self.r["thirdRequest"])
        self.assertEqual(len(self.r["notices"]), 1)


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F25BatchAndKillTargetDsh(unittest.TestCase):
    def test_two_ends_open_one_turn_and_a_model_kill_sends_nothing(self):
        r = f15_env.run_scenario("f25-batch-and-kill")
        self.assertEqual(r["requests"], 3)
        self.assertEqual(r["noticesPerRequest"], [0, 0, 2])
        self.assertEqual(len(r["notices"]), 2)

    def test_a_cancel_keeps_the_queued_notice_without_waking(self):
        r = f15_env.run_scenario("f25-cancel-requeue")
        # After the cancel: no new turn, the notice is not in the log, and the
        # runtime still holds it unacknowledged.
        self.assertEqual(
            r["afterCancel"],
            {"requests": 2, "status": "idle", "logged": 0, "unacknowledged": 1},
        )
        # The user carries on at once: that turn's first request carries it
        # exactly once, no extra turn opens, then it is acknowledged.
        self.assertEqual(r["requests"], 3)
        self.assertFalse(r["woke"])
        self.assertEqual(r["noticesInNextTurn"], 1)
        self.assertEqual(r["notices"], 1)
        self.assertEqual(r["unacknowledged"], 0)


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F25RestartTargetDsh(unittest.TestCase):
    def test_an_end_during_a_restart_is_delivered_once_and_carries_no_output(self):
        r = f15_env.run_scenario("f25-restart")
        self.assertEqual(r["requests"], 1)
        self.assertEqual(len(r["notices"]), 1)
        self.assertEqual(r["wakeRequest"].count("WATT_CODE_JOB_NOTICE_V1"), 1)
        self.assertNotIn("f25-secret-output", r["wakeRequest"])


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F25SourcesTargetDsh(unittest.TestCase):
    """AC-6: only the user's own message is a user message in the session log."""

    def test_steer_and_runtime_notices_are_notice_rows(self):
        inserted = f15_env.run_scenario("f25-sources")["inserted"]
        by_text = {
            item["text"].split("\n")[0][:30]: item["source"] for item in inserted
        }
        self.assertEqual(by_text["f25-real-user-text"], {"kind": "user"})
        runtime_notice = next(
            item for item in inserted if item["id"].startswith("rn1_")
        )
        self.assertEqual(
            runtime_notice["source"]["kind"], "watt-code-runtime-notice-v2"
        )
        self.assertEqual(runtime_notice["source"]["form"], "notice")
        self.assertEqual(
            runtime_notice["source"]["summary"], runtime_notice["text"].split("\n")[-1]
        )
        steer = next(
            item
            for item in inserted
            if item["text"].startswith("Continue using execute_code")
        )
        self.assertEqual(
            steer["source"],
            {
                "kind": "watt-code-steer",
                "form": "notice",
                "summary": "Continue or finish",
            },
        )
        self.assertEqual([item["source"]["kind"] for item in inserted].count("user"), 1)


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F25ResumeAgentTargetDsh(unittest.TestCase):
    def test_a_job_end_resumes_an_unopened_session_and_it_continues_by_itself(self):
        r = f15_env.run_scenario("f25-resume-agent")
        self.assertEqual(r["resumes"], 1)
        self.assertEqual(r["requests"], 2)
        self.assertEqual(r["wakeRequest"].count("WATT_CODE_JOB_NOTICE_V1"), 1)
        self.assertEqual(r["afterWake"], "🔵 [INFO] 0")
        self.assertEqual(len(r["notices"]), 1)


if __name__ == "__main__":
    unittest.main()
