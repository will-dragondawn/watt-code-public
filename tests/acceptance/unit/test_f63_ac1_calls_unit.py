"""F6.3 AC-1 unit: svc_bg returns at once and gives a standard Future; time limits end jobs and calls.

The coroutines here are plain asyncio ones; calls to a real service through the
background loop are covered by the target-DSH tests.
"""

import concurrent.futures
import os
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
service_client = f2_shell.service_client

FIRST = "ex1_11111111-1111-4111-8111-111111111111"
SETUP = """
import asyncio, sys
async def slow(value, seconds=0.5):
    await asyncio.sleep(seconds)
    return value
async def boom():
    await asyncio.sleep(0.1)
    raise error
async def three():
    return await asyncio.gather(slow(1), slow(2), slow(3))
async def exits():
    await asyncio.sleep(0.1)
    sys.exit(3)
error = ValueError("boom")
"""


def until(predicate, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class F63Ac1CallsUnit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="f63-ac1-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.server = f2_shell.server(str(self.root))
        self.ns = self.server.cell.namespace
        self.assertEqual(self.run_cell(SETUP)["outcome"], {"kind": "ok"})

    def run_cell(self, code: str) -> dict:
        return self.server.cell.run(code, FIRST, 2048)

    def ended(self) -> list[dict]:
        with self.server._ended_lock:
            return list(self.server._ended_jobs)

    def test_it_returns_at_once_and_the_call_outlives_the_cell(self):
        started = time.monotonic()
        result = self.run_cell("call = svc_bg(slow({'a': 1}), purpose='look it up')")
        self.assertEqual(result["outcome"], {"kind": "ok"}, result)
        self.assertLess(time.monotonic() - started, 0.3)
        call = self.ns["call"]
        self.assertIs(type(call), concurrent.futures.Future)
        self.assertRegex(call.id, r"^jb1_[0-9a-f-]{36}$")
        self.assertEqual(call.purpose, "look it up")
        self.assertFalse(call.done())
        self.assertEqual(self.ns["jobs"](), [call])
        self.assertTrue(until(call.done))
        self.assertEqual(call.result(), {"a": 1})
        self.assertTrue(until(lambda: self.ns["jobs"]() == []))

    def test_result_raises_the_exception_object_the_coroutine_raised(self):
        self.run_cell("call = svc_bg(boom(), purpose='p')")
        call = self.ns["call"]
        self.assertTrue(until(call.done))
        self.assertIs(call.exception(), self.ns["error"])
        result = self.run_cell("call.result()")
        self.assertEqual(result["outcome"]["kind"], "model_error")
        self.assertTrue(result["outcome"]["traceback"].endswith("ValueError: boom"))

    def test_a_model_visible_error_reads_the_same_through_result(self):
        self.ns["ToolError"] = service_client.ToolError
        self.run_cell(
            "async def fails():\n"
            "    raise ToolError('svc.ToolError: reader.fail: failed on purpose')\n"
            "call = svc_bg(fails(), purpose='p')"
        )
        self.assertTrue(until(self.ns["call"].done))
        direct = self.run_cell("await fails()")
        through = self.run_cell("call.result()")
        self.assertEqual(direct["outcome"], through["outcome"])
        self.assertEqual(
            through["outcome"],
            {
                "kind": "model_error",
                "traceback": "svc.ToolError: reader.fail: failed on purpose",
            },
        )

    def test_one_coroutine_that_gathers_three_takes_the_time_of_one(self):
        started = time.monotonic()
        self.run_cell("call = svc_bg(three(), purpose='p')")
        self.assertEqual(self.ns["call"].result(timeout=5), [1, 2, 3])
        self.assertLess(time.monotonic() - started, 1.2)

    def test_sys_exit_in_one_coroutine_leaves_the_others_and_later_calls_alone(self):
        self.run_cell(
            "other = svc_bg(slow('other', 0.6), purpose='p')\n"
            "exiting = svc_bg(exits(), purpose='p')"
        )
        self.assertIsInstance(self.ns["exiting"].exception(timeout=5), SystemExit)
        self.assertEqual(self.ns["other"].result(timeout=5), "other")
        self.run_cell("later = svc_bg(slow('later', 0.1), purpose='p')")
        self.assertEqual(self.ns["later"].result(timeout=5), "later")

    def test_a_call_with_a_timeout_is_cancelled_and_result_raises_timeout_error(self):
        self.run_cell("call = svc_bg(slow('late', 5), purpose='p', timeout=0.3)")
        call = self.ns["call"]
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            call.result(timeout=5)
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertTrue(
            until(lambda: self.ended() == [{"jobId": call.id, "cause": "timeout"}])
        )
        self.assertEqual(self.ns["jobs"](), [])

    def test_a_call_that_ends_within_its_timeout_is_untouched(self):
        self.run_cell("call = svc_bg(slow('in time', 0.1), purpose='p', timeout=5)")
        call = self.ns["call"]
        self.assertEqual(call.result(timeout=5), "in time")
        self.assertTrue(
            until(lambda: self.ended() == [{"jobId": call.id, "cause": "finished"}])
        )

    def test_a_job_with_a_timeout_loses_its_whole_group_and_keeps_its_output(self):
        self.run_cell(
            "job = sh_bg('echo a; sleep 30 & echo $! > child.pid; wait; echo b', "
            "purpose='p', timeout=0.5)"
        )
        job = self.ns["job"]
        self.assertTrue(until(lambda: (self.root / "child.pid").exists(), 3))
        child = int((self.root / "child.pid").read_text())
        self.assertTrue(until(lambda: job.returncode is not None, 8))
        self.assertLess(job.returncode, 0)
        self.assertEqual(job.stdout, "a\n")
        self.assertTrue(until(lambda: not alive(child), 5))
        self.assertTrue(
            until(lambda: self.ended() == [{"jobId": job.id, "cause": "timeout"}])
        )

    def test_a_timed_out_job_that_handles_sigterm_keeps_its_own_exit_code(self):
        self.run_cell(
            "job = sh_bg(\"trap 'exit 0' TERM; sleep 30 & wait\", purpose='p', timeout=0.5)"
        )
        job = self.ns["job"]
        self.assertTrue(until(lambda: job.returncode is not None, 8))
        self.assertEqual(job.returncode, 0)
        self.assertTrue(
            until(lambda: self.ended() == [{"jobId": job.id, "cause": "timeout"}])
        )

    def test_a_job_that_ends_within_its_timeout_is_untouched(self):
        self.run_cell("job = sh_bg('echo a', purpose='p', timeout=30)")
        job = self.ns["job"]
        self.assertTrue(until(lambda: job.returncode is not None))
        self.assertEqual((job.returncode, job.stdout), (0, "a\n"))
        self.assertTrue(
            until(lambda: self.ended() == [{"jobId": job.id, "cause": "finished"}])
        )
        # The timer is cancelled with the job: no thread waits out the 30 seconds.
        self.assertTrue(until(lambda: not job._timer.is_alive()))

    def test_a_timeout_that_is_not_a_positive_number_starts_nothing(self):
        for value in ("0", "-1", "True", "'5'"):
            for code, name in (
                (f"sh_bg('touch started', purpose='p', timeout={value})", "sh_bg"),
                (f"svc_bg(slow(1), purpose='p', timeout={value})", "svc_bg"),
            ):
                result = self.run_cell(code)
                self.assertEqual(
                    result["outcome"],
                    {
                        "kind": "model_error",
                        "traceback": f"{name}(timeout=...) must be a positive number of seconds, or None",
                    },
                    code,
                )
                self.assertIn(
                    result["outcome"]["traceback"], f63_texts.SKETCH, "sketch text"
                )
        self.assertEqual(self.ns["jobs"](), [])
        self.assertFalse((self.root / "started").exists())
        self.assertEqual(background_calls.running_calls(), [])


class _Request:
    def model_dump(self, **_):
        return {}


class F63Ac1DirectLimitUnit(unittest.TestCase):
    """R11: an awaited call has a fixed limit; a call on the background loop has none."""

    def setUp(self):
        root = tempfile.mkdtemp(prefix="f63-ac1-limit-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.server = f2_shell.server(root)
        self.ns = self.server.cell.namespace
        self.compared: list[str] = []

        async def send(service, tool, arguments, response_type):
            import asyncio

            await asyncio.sleep(1.0)
            return "done"

        async def compared(service):
            self.compared.append(service)
            return False

        for name, value in (
            ("_send", send),
            ("contract_changed", compared),
            ("DIRECT_CALL_LIMIT_SECONDS", 0.2),
            ("_allowed", frozenset({"reader"})),
        ):
            self.addCleanup(setattr, service_client, name, getattr(service_client, name))  # fmt: skip
            setattr(service_client, name, value)

        async def ask():
            return await service_client.call("reader", "ask", _Request, _Request(), None)  # fmt: skip

        self.ns["ask"] = ask

    def run_cell(self, code: str) -> dict:
        return self.server.cell.run(code, FIRST, 2048)

    def test_the_constant_is_sixty_and_the_text_carries_it(self):
        source = (f2_shell.RUNTIME / "service_client.py").read_text(encoding="utf-8")
        self.assertIn("\nDIRECT_CALL_LIMIT_SECONDS = 60\n", source)
        text = service_client.DIRECT_LIMIT_TEMPLATE.format(
            label="reader.ask", seconds=60
        )
        self.assertEqual(
            text,
            "svc.ToolError: reader.ask: no result within 60 seconds. The call was cancelled; "
            "whether the service finished it is unknown. Run a call this slow with svc_bg(...) "
            "and then the wait tool.",
        )
        self.assertIn(text, f63_texts.SKETCH)

    def test_an_awaited_call_past_the_limit_is_cancelled_with_the_fixed_text(self):
        started = time.monotonic()
        result = self.run_cell("await ask()")
        self.assertLess(time.monotonic() - started, 0.8)
        self.assertEqual(
            result["outcome"],
            {
                "kind": "model_error",
                "traceback": service_client.DIRECT_LIMIT_TEMPLATE.format(
                    label="reader.ask", seconds=0.2
                ),
            },
        )
        self.assertEqual(self.compared, [], "no contract comparison after the limit")

    def test_a_slow_contract_comparison_keeps_the_services_own_error(self):
        async def fails(service, tool, arguments, response_type):
            raise service_client._Failed("question: Field required")

        async def slow_comparison(service):
            import asyncio

            await asyncio.sleep(1.0)
            return True

        service_client._send = fails
        service_client.contract_changed = slow_comparison
        started = time.monotonic()
        result = self.run_cell("await ask()")
        self.assertLess(time.monotonic() - started, 0.8)
        self.assertEqual(
            result["outcome"],
            {
                "kind": "model_error",
                "traceback": "svc.ToolError: reader.ask: question: Field required",
            },
        )

    def test_the_same_call_through_svc_bg_runs_to_its_end(self):
        self.run_cell("call = svc_bg(ask(), purpose='p')")
        self.assertEqual(self.ns["call"].result(timeout=5), "done")

    def test_a_task_the_background_coroutine_creates_has_no_limit_either(self):
        self.run_cell(
            "import asyncio\n"
            "async def nested():\n"
            "    return await asyncio.gather(ask(), asyncio.create_task(ask()))\n"
            "call = svc_bg(nested(), purpose='p')"
        )
        self.assertEqual(self.ns["call"].result(timeout=5), ["done", "done"])

    def test_the_models_own_shorter_wait_for_is_a_timeout_error(self):
        result = self.run_cell(
            "import asyncio\n"
            "try:\n"
            "    await asyncio.wait_for(ask(), 0.05)\n"
            "except TimeoutError as error:\n"
            "    show_to_llm(type(error).__name__, size=64)"
        )
        self.assertEqual(result["outputs"], [{"text": "🔵 [INFO] TimeoutError"}], result)  # fmt: skip


if __name__ == "__main__":
    unittest.main()
