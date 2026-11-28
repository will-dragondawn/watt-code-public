"""F6.2 AC-1..AC-3: our own client against the test service, in the target DSH.

The scenarios live in the F6.1 helper (helpers/f61-target-dsh.mts) and run the
same way: the real host and preset plugins, real runtimes on the runtime
environment (which no longer holds the official MCP SDK), the target's
MockAdapter as the model, and tests/support/mock_service.py on its own
environment.
"""

import subprocess
import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_f61_target_dsh as f61  # noqa: E402

INFO = f61.INFO
STALE_LINE = f61.STALE_LINE
skip_reason = f61.skip_reason


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F62Ac1Forms(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rounds = f61.run("forms")["rounds"]

    def test_every_form_was_run(self):
        self.assertEqual(
            [round["flags"] for round in self.rounds],
            [
                ["--json"],
                ["--sse"],
                ["--json", "--page-size", "2"],
                ["--sse", "--page-size", "2"],
            ],  # fmt: skip
        )

    def test_the_scan_reads_every_function_and_the_title_and_version(self):
        for round in self.rounds:
            scan = round["scan"]
            self.assertEqual(
                (scan["ok"], scan["functions"], scan["title"], scan["version"]),
                (True, 5, "Mock Service", "0.3.1"),
                round["flags"],
            )
        self.assertEqual(len({round["scan"]["digest"] for round in self.rounds}), 1)

    def test_calls_and_help_are_the_same_in_every_form(self):
        for round in self.rounds:
            self.assertEqual(
                round["tools"][0],
                f"{INFO}[True, True, True, True, 'answer to q', 'raw: t']",
                round["flags"],
            )
            self.assertEqual(
                round["tools"][1],
                f"{INFO}# svc.reader\nask\nsummarize\nraw\nfail\nneeds_input",
                round["flags"],
            )

    def test_input_required_is_a_tool_error_with_the_fixed_text(self):
        for round in self.rounds:
            self.assertEqual(
                round["tools"][2],
                "svc.ToolError: reader.needs_input: "
                "the service asked for more input, which is not supported",
                round["flags"],
            )
            self.assertEqual(round["stale"], [], round["flags"])

    def test_one_call_is_exactly_one_request(self):
        for round in self.rounds:
            self.assertEqual(round["requests"], ["POST tools/call"], round["flags"])

    def test_the_runtime_environment_cannot_import_the_official_sdk(self):
        python = f61.runtime_env.ensure(str(f61.f1_env.PINNED_PYTHON))
        for module in ("mcp", "mcp_types"):
            done = subprocess.run(
                [str(python), "-I", "-c", f"import {module}"],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(done.returncode, 0, module)
            self.assertIn("ModuleNotFoundError", done.stderr)
        done = subprocess.run(
            [
                str(python),
                "-I",
                "-c",
                "import httpx2, pydantic, datamodel_code_generator",
            ],  # fmt: skip
            capture_output=True,
            text=True,
        )
        self.assertEqual(done.returncode, 0, done.stderr)


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F62Ac2Slow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f61.run("slow")
        cls.tools = cls.r["tools"]

    def test_a_call_answered_after_eight_seconds_succeeds(self):
        self.assertEqual(self.tools[0], f"{INFO}['raw: slow', True]")

    def test_a_timeout_is_a_timeout_and_the_next_call_works(self):
        self.assertTrue(self.tools[1].endswith("\nTimeoutError"), self.tools[1])
        self.assertNotIn("ToolError", self.tools[1])
        self.assertLess(self.r["timeoutMs"], 3000)
        self.assertEqual(self.tools[2], f"{INFO}raw: after the timeout")

    def test_the_cancel_interrupts_the_call_and_keeps_the_runtime(self):
        # The service would answer after 30 s; the cancel ends the turn long before.
        self.assertLess(self.r["cancelMs"], 5000)
        self.assertEqual(self.r["runtime"]["state"], "in-use")
        self.assertEqual(
            self.r["interrupted"],
            {"value": {"outputs": [], "outcome": {"kind": "interrupted"}}},
        )
        self.assertEqual(
            self.tools[-1], f"{INFO}['raw: after the cancel', 'raw: slow']"
        )


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F62Ac3Notify(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f61.run("notify")

    def test_a_service_that_stops_and_returns_unchanged_is_not_stale(self):
        scan = self.r["scanWhileDown"]
        self.assertEqual((scan["ok"], scan["digest"]), (False, self.r["digestBefore"]))
        self.assertEqual(self.r["staleWhileDown"], [])
        self.assertEqual(self.r["staleAfterRestart"], [])

    def test_a_call_while_no_host_is_connected_fails(self):
        # service-relay (spec, known): service calls go through the host's relay,
        # so with no host the call fails and nothing can be compared; the
        # notice-free path below still leaves the runtime unmarked.
        self.assertTrue(
            self.r["lostFailure"].startswith(f"{INFO}svc.ToolError: reader.ask: "),
            self.r["lostFailure"],
        )
        self.assertNotIn(STALE_LINE, self.r["lostFailure"])

    def test_the_lost_notice_left_the_runtime_unmarked(self):
        self.assertEqual(
            self.r["afterLost"], {"digest": self.r["digestBefore"], "stale": []}
        )

    def test_the_next_failure_marks_it(self):
        self.assertNotEqual(self.r["digestAfter"], self.r["digestBefore"])
        self.assertEqual(self.r["afterSecond"]["stale"], ["reader"])

    def test_a_contract_that_cannot_be_generated_marks_the_runtime(self):
        self.assertEqual(
            self.r["tools"][-1],
            "svc.ToolError: reader.ask: Internal server error\n" + STALE_LINE,
        )
        scan = self.r["brokenScan"]
        self.assertIn('type "Answer" is defined differently', scan["error"])
        self.assertEqual(scan["digest"], "0" * 64)
        self.assertEqual(self.r["afterBroken"]["staleServices"], ["reader"])
        self.assertEqual(self.r["afterBroken"]["state"], "in-use")


if __name__ == "__main__":
    unittest.main()
