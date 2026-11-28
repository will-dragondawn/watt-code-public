"""F6.3 AC-2 / AC-4 unit: every background call is settled once, announced as the table says, and logged without its content."""

import concurrent.futures
import json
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
import f63_texts  # noqa: E402

background_calls = f2_shell.background_calls

FIRST = "ex1_11111111-1111-4111-8111-111111111111"
SECRET = "SENTINEL-7f3a"
SETUP = f"""
import asyncio
async def slow(value, seconds=0.3):
    await asyncio.sleep(seconds)
    return value
async def boom(text):
    await asyncio.sleep(0.05)
    raise ValueError(text)
async def cancels_itself():
    await asyncio.sleep(0.05)
    raise asyncio.CancelledError
async def swallows(seconds):
    try:
        await asyncio.sleep(30)
    except asyncio.CancelledError:
        await asyncio.sleep(seconds)
    return "kept {SECRET}"
async def own_timeout():
    return await asyncio.wait_for(asyncio.sleep(30), 0.1)
async def shows():
    show_to_llm("from the coroutine", size=64)
"""


def until(predicate, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class F63SettleUnit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="f63-settle-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.server = f2_shell.server(str(self.root))
        self.ns = self.server.cell.namespace
        self.runtime_dir = Path(self.server.commands_log.path).parent
        self.run_cell(SETUP)

    def run_cell(self, code: str) -> dict:
        result = self.server.cell.run(code, FIRST, 2048)
        self.assertEqual(result["outcome"], {"kind": "ok"}, result)
        return result

    def ended(self) -> list[dict]:
        with self.server._ended_lock:
            return list(self.server._ended_jobs)

    def settled(self, call) -> bool:
        return all(item.id != call.id for item in background_calls.running_calls())

    def events(self, call) -> list[str]:
        lines = Path(self.server.commands_log.path).read_text().splitlines()
        return [line.split(" ", 3)[3] for line in lines if f" {call.id} {FIRST} " in line]  # fmt: skip

    def index(self, call) -> list[dict]:
        lines = (self.runtime_dir / "jobs.jsonl").read_text().splitlines()
        return [record for record in map(json.loads, lines) if record["id"] == call.id]

    def assert_ending(self, call, word: str, ending: str, cause: str | None) -> None:
        """One start and one end line, the index's two records, and the notice (or none)."""
        # The runtime leaves the running list first and writes both end records
        # right after: wait for those too, not only for the first step.
        self.assertTrue(until(lambda: self.settled(call) and len(self.events(call)) == 2 and len(self.index(call)) == 2))  # fmt: skip
        start, end = self.events(call)
        self.assertEqual(start, f"start purpose={call.purpose} svc_bg {self.name}")
        self.assertRegex(end, rf"^end {re.escape(word)} \d+\.\ds$")
        first, last = self.index(call)
        self.assertEqual(
            first,
            {
                "v": 1,
                "event": "start",
                "kind": "call",
                "id": call.id,
                "args": self.name,
                "purpose": call.purpose,
                "executionId": FIRST,
                "startedAt": first["startedAt"],
            },
        )
        self.assertEqual(
            last,
            {"v": 1, "event": "end", "id": call.id, "ending": ending, "endedAt": last["endedAt"]},
        )  # fmt: skip
        time.sleep(0.1)  # a second notice would show up here
        expected = [] if cause is None else [{"jobId": call.id, "cause": cause}]
        self.assertEqual(self.ended(), expected)
        self.assertNotIn(call, self.ns["jobs"]())

    def submit(self, expression: str, extra: str = "") -> concurrent.futures.Future:
        self.name = expression.split("(")[0]
        self.run_cell(f"call = svc_bg({expression}, purpose='why it runs'{extra})")
        return self.ns["call"]

    def test_returned(self):
        call = self.submit(f"slow('{SECRET}', 0.1)")
        self.assertEqual(call.result(timeout=5), SECRET)
        self.assert_ending(call, "returned", "returned", "finished")

    def test_raised(self):
        call = self.submit(f"boom('{SECRET}')")
        self.assertIsInstance(call.exception(timeout=5), ValueError)
        self.assert_ending(call, "raised ValueError", "raised", "finished")

    def test_the_coroutine_ends_itself_with_a_cancel(self):
        call = self.submit("cancels_itself()")
        self.assertTrue(until(call.done))
        self.assertTrue(call.cancelled())
        self.assert_ending(call, "cancelled", "cancelled", "finished")

    def test_the_model_cancels_a_running_call(self):
        call = self.submit("slow(1, 30)")
        time.sleep(0.2)
        self.assertTrue(call.cancel())
        self.assertTrue(call.done() and call.cancelled())
        with self.assertRaises(concurrent.futures.CancelledError):
            call.result()
        self.assert_ending(call, "cancelled", "cancelled", None)

    def test_the_model_cancels_right_after_submitting(self):
        self.name = "slow"
        self.run_cell(
            "call = svc_bg(slow(1, 30), purpose='why it runs')\ncall.cancel()"
        )
        call = self.ns["call"]
        self.assertTrue(call.cancelled())
        self.assert_ending(call, "cancelled", "cancelled", None)

    def test_a_cancelled_call_stays_listed_until_its_task_really_ends(self):
        call = self.submit("swallows(0.8)")
        time.sleep(0.2)
        call.cancel()
        self.assertTrue(call.done() and call.cancelled())
        time.sleep(0.3)
        (record,) = background_calls.running_calls()
        self.assertTrue(record.cancelling)
        self.assertEqual(self.ns["jobs"](), [call])
        # The coroutine returned a value after swallowing the cancel; the model cancelled it, so no notice.
        self.assert_ending(call, "cancelled", "cancelled", None)

    def test_a_host_stop_after_the_models_cancel_changes_nothing(self):
        call = self.submit("swallows(0.8)")
        time.sleep(0.2)
        call.cancel()
        time.sleep(0.2)
        # A stale panel still shows Stop: the cleanup is not cancelled again.
        self.assertFalse(background_calls.kill_call(call.id))
        (record,) = background_calls.running_calls()
        self.assertIsNone(record.stopper)
        time.sleep(0.3)
        self.assertEqual(background_calls.running_calls(), [record])
        self.assert_ending(call, "cancelled", "cancelled", None)

    def test_what_a_call_started_ends_with_it(self):
        self.run_cell(
            "late = []\n"
            "async def writes_late():\n"
            "    await asyncio.sleep(0.5)\n"
            "    late.append('ran')\n"
            "async def several():\n"
            "    return await asyncio.gather(boom('first'), writes_late())\n"
            "other = svc_bg(slow('other', 0.6), purpose='p')"
        )
        call = self.submit("several()")
        self.assertIsInstance(call.exception(timeout=5), ValueError)
        # Another call's task is not touched.
        self.assertEqual(self.ns["other"].result(timeout=5), "other")
        time.sleep(0.3)
        self.assertEqual(self.ns["late"], [])

    def test_an_interrupt_meant_for_the_cell_passes_a_background_thread_by(self):
        import signal
        import threading

        inside, leave, raised = threading.Event(), threading.Event(), []

        def background() -> None:
            try:
                with self.server.defer_interrupts():
                    inside.set()
                    leave.wait(5)
            except BaseException as error:  # noqa: BLE001 - the test records it
                raised.append(error)

        thread = threading.Thread(target=background)
        thread.start()
        self.assertTrue(inside.wait(5))
        self.server._executing = True
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.server._on_sigint(signal.SIGINT, None)
            leave.set()
            thread.join(5)
        finally:
            self.server._executing = False
        self.assertEqual(raised, [])
        self.assertFalse(self.server._deferred_interrupt)

    def test_an_interrupt_while_the_loop_thread_starts_leaves_the_next_call_working(
        self,
    ):
        import threading
        from unittest import mock

        self.addCleanup(setattr, background_calls, "_loop", background_calls._loop)
        background_calls._loop = None
        with mock.patch.object(
            threading.Thread, "start", side_effect=KeyboardInterrupt
        ):
            result = self.server.cell.run("svc_bg(slow(1), purpose='p')", FIRST, 2048)
        self.assertEqual(result["outcome"]["kind"], "interrupted", result)
        self.assertIsNone(background_calls._loop)
        self.assertEqual(background_calls.running_calls(), [])
        self.name = "slow"
        self.run_cell("call = svc_bg(slow('second', 0.1), purpose='why it runs')")
        self.assertEqual(self.ns["call"].result(timeout=5), "second")

    def test_the_host_stops_a_call(self):
        call = self.submit("slow(1, 30)")
        time.sleep(0.2)
        self.assertTrue(background_calls.kill_call(call.id))
        self.assertTrue(until(call.done))
        self.assertTrue(call.cancelled())
        self.assert_ending(call, "stopped", "stopped", "stopped")
        self.assertFalse(background_calls.kill_call(call.id))

    def test_the_host_stops_a_call_that_swallows_the_cancel_and_returns(self):
        call = self.submit("swallows(0.2)")
        time.sleep(0.2)
        self.assertTrue(background_calls.kill_call(call.id))
        self.assertEqual(call.result(timeout=5), f"kept {SECRET}")
        self.assert_ending(call, "returned", "returned", "finished")

    def test_the_time_limit_ends_a_call(self):
        call = self.submit(f"slow('{SECRET}', 30)", ", timeout=0.2")
        self.assertIsInstance(call.exception(timeout=5), TimeoutError)
        self.assert_ending(call, "timeout", "timeout", "timeout")

    def test_the_coroutines_own_shorter_timeout_is_an_ordinary_exception(self):
        call = self.submit("own_timeout()", ", timeout=10")
        self.assertIsInstance(call.exception(timeout=5), TimeoutError)
        self.assert_ending(call, "raised TimeoutError", "raised", "finished")

    def test_the_model_stops_a_call_before_its_time_limit(self):
        call = self.submit("slow(1, 30)", ", timeout=10")
        time.sleep(0.2)
        call.cancel()
        self.assert_ending(call, "cancelled", "cancelled", None)

    def test_the_host_stops_a_call_before_its_time_limit(self):
        call = self.submit("slow(1, 30)", ", timeout=10")
        time.sleep(0.2)
        background_calls.kill_call(call.id)
        self.assert_ending(call, "stopped", "stopped", "stopped")

    def test_a_job_the_model_or_the_host_ends_before_its_time_limit(self):
        self.run_cell("job = sh_bg('sleep 30', purpose='p', timeout=10)\njob.kill()")
        self.assertTrue(until(lambda: self.ns["job"].returncode is not None))
        time.sleep(0.2)
        self.assertEqual(self.ended(), [])
        self.run_cell("job = sh_bg('sleep 30', purpose='p', timeout=10)")
        job = self.ns["job"]
        self.assertTrue(f2_shell.jobs.kill_job(job.id))
        self.assertTrue(
            until(lambda: self.ended() == [{"jobId": job.id, "cause": "stopped"}])
        )

    def test_no_log_carries_arguments_results_or_exception_text(self):
        for expression in (f"slow('{SECRET}', 0.05)", f"boom('{SECRET}')"):
            call = self.submit(expression)
            self.assertTrue(until(lambda call=call: self.settled(call)))
        logged = "".join(
            path.read_text(errors="replace")
            for path in self.runtime_dir.rglob("*")
            if path.is_file()
        )
        self.assertIn("svc_bg slow", logged)
        self.assertNotIn(SECRET, logged)
        self.assertNotIn(SECRET, json.dumps(self.ended()))
        self.assertEqual(self.server.journal.records, [])

    def test_show_to_llm_inside_the_coroutine_is_dropped(self):
        result = self.run_cell(
            "import time\ncall = svc_bg(shows(), purpose='p')\ntime.sleep(0.3)"
        )
        self.assertEqual(result["outputs"], [])
        self.assertIsNone(self.ns["call"].result(timeout=5))

    def test_jobs_lists_both_kinds_in_start_order(self):
        self.run_cell(
            "a = svc_bg(slow(1, 30), purpose='p')\n"
            "b = sh_bg('sleep 30', purpose='p')\n"
            "c = svc_bg(slow(1, 30), purpose='p')\n"
            "d = sh_bg('sleep 30', purpose='p')\n"
            "listed = jobs()"
        )
        ns = self.ns
        self.assertEqual(ns["listed"], [ns["a"], ns["b"], ns["c"], ns["d"]])
        self.run_cell("a.cancel(); c.cancel(); b.kill(); d.kill()")
        self.assertTrue(until(lambda: ns["jobs"]() == []))

    def test_argument_errors_are_the_sketch_texts_and_submit_nothing(self):
        cases = (
            ("svc_bg(slow, purpose='p')", "svc_bg(coro) must be a coroutine: call the async function without await, e.g. svc_bg(ask(request), purpose=\"...\")"),
            ("svc_bg(slow(1), purpose=3)", "svc_bg(purpose=...) must be a str: one short sentence"),
            ("svc_bg(slow(1), purpose='  ')", "svc_bg(purpose=...) must not be empty: one short sentence"),
        )  # fmt: skip
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("error")  # a coroutine left unclosed would warn
            for code, text in cases:
                result = self.server.cell.run(code, FIRST, 2048)
                self.assertEqual(
                    result["outcome"], {"kind": "model_error", "traceback": text}, code
                )
                self.assertIn(text, f63_texts.SKETCH)
        self.assertEqual(self.ns["jobs"](), [])
        self.assertFalse((self.runtime_dir / "jobs.jsonl").exists())
        self.assertFalse(Path(self.server.commands_log.path).exists())

    def test_svc_bg_exists_without_any_service_and_its_doc_is_the_prompt_entry(self):
        self.assertEqual(self.ns["svc_bg"].__doc__, f63_texts.SVC_BG)


if __name__ == "__main__":
    unittest.main()
