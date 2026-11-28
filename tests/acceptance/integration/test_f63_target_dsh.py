"""F6.3 (service-background-calls) AC-1 to AC-4 on the target DSH.

The scenarios live in the F6.1 helper (helpers/f61-target-dsh.mts) and run the
same way: the real host and preset plugins, real runtimes on the runtime
environment, the target's MockAdapter as the model, and
tests/support/mock_service.py with its delay flag. The browser half of AC-3 is
a manual walk with screenshots, recorded on the acceptance task.
"""

import json
import re
import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit" / "helpers"))

import f63_texts  # noqa: E402
import test_f61_target_dsh as f61  # noqa: E402

INFO = f61.INFO
skip_reason = f61.skip_reason
JOB_ID = re.compile(r"jb1_[0-9a-f-]{36}")
WAITED = "the background work"
WAIT_REJECTED = "No background job is running; continue the task or finish with complete or give_up."
FAILED = "svc.ToolError: reader.fail: failed on purpose: why"


def ended(job_id: str) -> str:
    return f"Background job {job_id} has ended."


def stopped(job_id: str) -> str:
    return f"Background job {job_id} was stopped by the user."


def timed_out(job_id: str) -> str:
    return f"Background job {job_id} timed out and was stopped."


def ids(text: str) -> list[str]:
    return JOB_ID.findall(text)


def logged(result: dict) -> dict[str, str]:
    """The sentence of each notice in the session log, by job id; one per job or the test fails."""
    by_job: dict[str, str] = {}
    for notice in result["notices"]:
        header, body, sentence = notice["text"].split("\n")
        job_id = json.loads(body)["jobId"]
        assert job_id not in by_job, f"two notices for {job_id}"
        assert header == "WATT_CODE_JOB_NOTICE_V1"
        assert notice["source"]["summary"] == sentence
        by_job[job_id] = sentence
    return by_job


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F63Ac1Background(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f61.run("bg")
        cls.tools = cls.r["tools"]

    def test_svc_bg_returns_within_a_second_with_a_standard_future(self):
        (call_id,) = ids(self.tools[0])
        self.assertEqual(
            self.tools[0],
            f"{INFO}[True, False, 'concurrent.futures._base.Future', '{call_id}', 'one slow question']",
        )

    def test_wait_ends_the_turn_and_the_notice_wakes_it_with_the_calls_id(self):
        (call_id,) = ids(self.tools[0])
        self.assertEqual(self.tools[2], WAITED)
        # Requests 0-2 are the first turn; request 3 opens the woken one.
        self.assertEqual(self.r["wake"][ended(call_id)], 3)

    def test_the_result_is_the_response_type_with_typed_nested_fields(self):
        self.assertEqual(self.tools[3], f"{INFO}[True, True, True, 'answer to bg']")

    def test_three_gathered_calls_take_the_time_of_one(self):
        self.assertEqual(
            self.tools[4],
            f"{INFO}[['answer to 0', 'answer to 1', 'answer to 2'], True]",
        )

    def test_a_tool_error_reads_the_same_through_result_as_when_awaited(self):
        self.assertEqual(self.tools[5], FAILED)
        self.assertEqual(self.tools[6], FAILED)

    def test_the_call_outlives_complete(self):
        self.assertEqual(self.tools[8], "done")
        self.assertEqual(self.tools[9], f"{INFO}answer to after complete")

    def test_the_call_outlives_a_cancelled_turn_and_its_interrupted_cell(self):
        # tools[11] is the sleeping cell the user's cancel interrupted.
        self.assertNotIn(INFO, self.tools[11])
        self.assertEqual(self.tools[12], f"{INFO}answer to after cancel")

    def test_every_ended_call_has_exactly_one_notice(self):
        notices = logged(self.r)
        self.assertEqual(len(notices), 5)
        self.assertEqual(set(notices.values()), {ended(job) for job in notices})

    def test_switching_runtimes_ends_the_old_runtimes_calls_without_a_notice(self):
        (lost,) = ids(self.tools[13])
        self.assertEqual(self.r["oldRuntime"], "dead")
        # The call would have reached the service two seconds after the switch.
        self.assertEqual(self.r["after"], self.r["before"])
        self.assertNotIn(lost, logged(self.r))


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F63Ac1Limits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f61.run("limit")
        cls.tools = cls.r["tools"]

    def test_an_awaited_call_past_the_limit_is_cancelled_with_the_fixed_text(self):
        # The runtime's constant was shortened to 2 for this test; the text carries it.
        expected = f63_texts.SKETCH[f63_texts.SKETCH.index("svc.ToolError: reader.ask: no result within") :]  # fmt: skip
        expected = expected[: expected.index("\n")].replace("60 seconds", "2 seconds")
        self.assertEqual(self.tools[1], expected)
        self.assertEqual(self.tools[2], f"{INFO}True")

    def test_no_function_list_is_read_after_the_limit(self):
        # The lines before the call are the scan; nothing follows the one call.
        self.assertEqual(self.r["afterLimit"][-1], "POST tools/call")
        self.assertEqual(self.r["afterLimit"].count("POST tools/call"), 1)

    def test_the_same_call_through_svc_bg_runs_to_its_end(self):
        self.assertEqual(self.tools[3], WAITED)
        self.assertEqual(self.tools[4], f"{INFO}answer to in the background")

    def test_the_models_own_shorter_wait_for_is_a_timeout_error(self):
        self.assertTrue(self.tools[5].endswith("\nTimeoutError"), self.tools[5])
        self.assertNotIn("ToolError", self.tools[5])

    def test_a_timed_out_call_and_job(self):
        self.assertEqual(self.tools[8], f"{INFO}['TimeoutError', True, 'a\\n']")
        self.assertEqual(self.r["alive"], [False, False])

    def test_both_get_the_timeout_notice_once(self):
        limited, job = ids(self.tools[6])
        notices = logged(self.r)
        self.assertEqual(notices[limited], timed_out(limited))
        self.assertEqual(notices[job], timed_out(job))
        for job_id in (limited, job):
            # w2 is request 7; the notices arrive in the turn it ended.
            self.assertGreaterEqual(self.r["wake"][timed_out(job_id)], 8)


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F63Ac2Notices(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f61.run("notice")
        cls.tools = cls.r["tools"]
        cls.notices = logged(cls.r)

    def test_wait_with_only_a_background_call_ends_the_turn_and_is_woken(self):
        (a,) = ids(self.tools[0])
        self.assertEqual(self.tools[0], f"{INFO}['{a}', True]")
        self.assertEqual(self.tools[1], WAITED)
        self.assertEqual(self.r["wake"][ended(a)], 2)
        self.assertEqual(self.notices[a], ended(a))

    def test_a_call_ending_during_a_cell_is_announced_at_the_next_step(self):
        (b,) = ids(self.tools[2])
        self.assertEqual(self.tools[3], f"{INFO}slept")
        # Request 3 started the sleeping cell; request 4 follows it.
        self.assertEqual(self.r["wake"][ended(b)], 4)
        self.assertEqual(self.notices[b], ended(b))

    def test_a_cancelled_call_is_done_at_once_but_listed_until_it_really_ends(self):
        (c,) = ids(self.tools[4])
        self.assertEqual(
            self.tools[4],
            f"{INFO}['{c}', True, True, True, 'concurrent.futures._base.CancelledError', True]",
        )
        # Only the cancelled call is running: wait would wake nobody.
        self.assertEqual(self.tools[5], WAIT_REJECTED)
        self.assertEqual(self.tools[6], f"{INFO}[]")
        self.assertNotIn(c, self.notices)

    def test_a_call_cancelled_right_after_submitting_is_settled_without_a_notice(self):
        (d,) = ids(self.tools[7])
        self.assertEqual(self.tools[7], f"{INFO}['{d}', True, []]")
        self.assertNotIn(d, self.notices)

    def test_jobs_lists_commands_and_calls_in_start_order(self):
        self.assertTrue(self.tools[8].endswith(", True]"), self.tools[8])
        for job_id in ids(self.tools[8]):  # ended by the model: no notice
            self.assertNotIn(job_id, self.notices)

    def test_there_are_no_other_notices_and_no_extra_turn(self):
        self.assertEqual(len(self.notices), 2)
        self.assertEqual(self.r["requests"], 10)


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F63Ac2Timeouts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f61.run("timeouts")
        cls.tools = cls.r["tools"]
        cls.notices = logged(cls.r)

    def test_a_timed_out_call_wakes_the_agent_with_the_third_sentence(self):
        (m,) = ids(self.tools[0])
        self.assertEqual(self.r["wake"][timed_out(m)], 2)
        self.assertEqual(self.notices[m], timed_out(m))

    def test_a_timed_out_command_job_gets_the_same_sentence(self):
        (n,) = ids(self.tools[2])
        self.assertEqual(self.r["wake"][timed_out(n)], 4)
        self.assertEqual(self.notices[n], timed_out(n))

    def test_the_coroutines_own_shorter_timeout_is_an_ordinary_end(self):
        (f,) = ids(self.tools[4])
        self.assertEqual(self.r["wake"][ended(f)], 6)
        self.assertEqual(self.notices[f], ended(f))
        self.assertIn("'TimeoutError', []]", self.tools[6])

    def test_jobs_the_model_ended_before_their_limit_send_nothing(self):
        g, q = ids(self.tools[6])
        self.assertNotIn(g, self.notices)
        self.assertNotIn(q, self.notices)

    def test_jobs_the_user_stopped_before_their_limit_say_so(self):
        (p,) = ids(self.tools[7])
        (s,) = ids(self.tools[9])
        self.assertEqual(self.r["stops"], [True, True])
        self.assertEqual(self.notices[p], stopped(p))
        self.assertEqual(self.notices[s], stopped(s))
        self.assertEqual(self.r["wake"][stopped(p)], 9)
        self.assertEqual(self.r["wake"][stopped(s)], 11)

    def test_each_announced_job_has_exactly_one_notice(self):
        self.assertEqual(len(self.notices), 5)


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F63Ac2Restart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f61.run("bgrestart")

    def test_a_call_that_ended_while_no_host_ran_is_announced_once(self):
        call_id = self.r["callId"]
        self.assertEqual(logged(self.r), {call_id: ended(call_id)})
        self.assertEqual(self.r["wake"], {ended(call_id): 0})
        # One woken turn (the cell and complete), none for the second reconnect.
        self.assertEqual(self.r["requests"], 2)

    def test_its_result_is_still_in_memory(self):
        # service-relay (spec, known): the call needs the host's relay, so a call
        # across a host restart fails; its ending is still kept and announced once.
        self.assertTrue(
            self.r["tools"][0].startswith("svc.ToolError: reader.ask: "),
            self.r["tools"][0],
        )


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F63Ac3Panel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f61.run("bgpanel")
        cls.tools = cls.r["tools"]
        cls.notices = logged(cls.r)

    def test_the_panel_lists_a_call_by_purpose_and_name_without_paths(self):
        (job,) = self.r["listedPlain"]
        self.assertEqual(
            job,
            {
                "id": ids(self.tools[0])[0],
                "kind": "call",
                "args": "ask",
                "purpose": "read the design notes",
                "startedAt": job["startedAt"],
                "cancelling": False,
            },
        )

    def test_the_panels_stop_cancels_the_call_and_tells_the_agent(self):
        (plain,) = ids(self.tools[0])
        self.assertTrue(self.r["stops"][0]["ok"])
        self.assertEqual(self.notices[plain], stopped(plain))
        self.assertEqual(self.r["wake"][stopped(plain)], 2)
        self.assertEqual(self.tools[2], f"{INFO}[True, []]")

    def test_a_call_that_swallows_the_stop_and_returns_is_an_ordinary_end(self):
        (kept,) = ids(self.tools[3])
        self.assertEqual(self.r["listedKept"][0]["args"], "keeps")
        self.assertTrue(self.r["stops"][1]["ok"])
        self.assertEqual(self.notices[kept], ended(kept))
        self.assertEqual(self.tools[5], f"{INFO}[False, 'kept']")

    def test_a_call_the_model_cancelled_shows_as_cancelling_until_it_ends(self):
        self.assertEqual(
            (self.r["cancelling"]["args"], self.r["cancelling"]["cancelling"]),
            ("stubborn", True),
        )
        self.assertNotIn(self.r["cancelling"]["id"], self.notices)

    def test_cells_and_jobs_ending_change_the_job_list_not_any_selection(self):
        # A selection change locks every composer until it has listed again.
        self.assertGreaterEqual(self.r["jobsChanges"], 1)
        self.assertEqual(self.r["selectionChanges"], [])

    def test_stopping_a_call_that_is_not_running_is_refused_like_a_command_job(self):
        refused = self.r["stops"][2]
        self.assertEqual((refused["ok"], refused["code"]), (False, "BAD_REQUEST"))
        self.assertIn("is not running", refused["message"])

    def test_the_job_history_names_each_call_and_how_it_ended(self):
        self.assertEqual(
            [
                (job["kind"], job["args"], job["purpose"], job["ending"])
                for job in self.r["history"]
            ],
            [
                ("call", "stubborn", "slow to cancel", "cancelled"),
                ("call", "keeps", "returns a value when stopped", "returned"),
                ("call", "ask", "read the design notes", "stopped"),
            ],
        )


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F63Ac4Invariant(unittest.TestCase):
    """The rejection test of invariant 1 for background calls, and the fixed model-visible texts."""

    @classmethod
    def setUpClass(cls):
        cls.r = f61.run("bgsecret")
        cls.returned, cls.raised, cls.cancelled, cls.stopped, cls.limited, cls.shown = cls.r["ids"]  # fmt: skip
        cls.notices = logged(cls.r)

    def test_nothing_of_a_call_reaches_the_model_the_session_or_the_logs(self):
        self.assertFalse(self.r["secretInRequests"])
        self.assertFalse(self.r["requestSecretInRequests"])
        self.assertEqual(self.r["secretInLogs"], [])
        self.assertEqual(
            self.r["files"], ["commands.log", "jobs.jsonl", "runtime.jsonl"]
        )

    def test_each_notice_is_the_fixed_template_with_only_the_job_id(self):
        self.assertEqual(
            self.notices,
            {
                self.returned: ended(self.returned),
                self.raised: ended(self.raised),
                self.shown: ended(self.shown),
                self.limited: timed_out(self.limited),
                self.stopped: stopped(self.stopped),
            },
        )
        self.assertTrue(self.r["stop"])

    def test_show_to_llm_inside_a_coroutine_reaches_no_one(self):
        self.assertNotIn("from the coroutine", json.dumps(self.r["tools"]))
        self.assertEqual(self.r["tools"][2], f"{INFO}Answer")

    def test_commands_log_has_one_start_and_one_end_line_per_call(self):
        expected = {
            self.returned: ("returns", "ask", "returned"),
            self.raised: ("raises", "fail", "raised ToolError"),
            self.cancelled: ("cancelled by the model", "ask", "cancelled"),
            self.stopped: ("stopped by the user", "lingers", "stopped"),
            self.limited: ("times out", "lingers", "timeout"),
            self.shown: ("shows", "shows", "returned"),
        }
        for job_id, (purpose, name, word) in expected.items():
            lines = [line for line in self.r["commandsLog"] if f" {job_id} " in line]
            self.assertEqual(len(lines), 2, lines)
            start, end = (line.split(" ", 3) for line in lines)
            self.assertRegex(start[2], r"^ex1_[0-9a-f-]{36}$")
            self.assertEqual(start[2], end[2])
            self.assertEqual(start[3], f"start purpose={purpose} svc_bg {name}")
            self.assertRegex(end[3], rf"^end {re.escape(word)} \d+\.\ds$")

    def test_the_job_index_has_the_sketchs_two_records_per_call(self):
        endings = {
            self.returned: "returned",
            self.raised: "raised",
            self.cancelled: "cancelled",
            self.stopped: "stopped",
            self.limited: "timeout",
            self.shown: "returned",
        }
        for job_id, ending in endings.items():
            start, end = (record for record in self.r["index"] if record["id"] == job_id)  # fmt: skip
            self.assertEqual(
                set(start),
                {"v", "event", "kind", "id", "args", "purpose", "executionId", "startedAt"},
            )  # fmt: skip
            self.assertEqual((start["event"], start["kind"]), ("start", "call"))
            self.assertEqual(set(end), {"v", "event", "id", "ending", "endedAt"})
            self.assertEqual((end["event"], end["ending"]), ("end", ending))

    def test_the_model_sees_four_tools_and_the_sketchs_texts(self):
        self.assertEqual(
            self.r["toolNames"], ["complete", "execute_code", "give_up", "wait"]
        )
        self.assertEqual(self.r["waitDescription"], f63_texts.WAIT_DESCRIPTION)
        system = self.r["system"]
        self.assertEqual(system.count("\n\n" + f63_texts.SVC_BG + "\n\n"), 1)
        for line in (
            f63_texts.TOP_LEVEL_AWAIT,
            f63_texts.SH_BG_SIGNATURE,
            f63_texts.SH_BG_FIRST_SENTENCE,
            f63_texts.JOBS_LINE,
            f63_texts.RULE_2,
            f63_texts.RULE_3,
        ):
            self.assertEqual(system.split("\n").count(line), 1, line)


if __name__ == "__main__":
    unittest.main()
