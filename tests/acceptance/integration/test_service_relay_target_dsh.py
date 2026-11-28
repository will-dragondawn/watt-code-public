"""service-relay AC-1 to AC-5 on the target DSH (and invariant 2's rejection test).

The scenarios live in the F6.1 helper (helpers/f61-target-dsh.mts) and run the
same way: the real host and preset plugins with DSH's local credential store,
real runtimes, the target's MockAdapter as the model, and
tests/support/mock_service.py (with --require-auth and --log-requests). The
panel half of AC-6 is a browser walk with screenshots, recorded on the
acceptance task.
"""

import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_f61_target_dsh as f61  # noqa: E402

INFO = f61.INFO
skip_reason = f61.skip_reason
SECRET = "Bearer SENTINEL-service-relay-ac2"
PROTOCOL_HEADERS = {"accept", "content-type", "mcp-protocol-version", "mcp-method", "mcp-name"}  # fmt: skip
# What the upstream connection itself carries; none of it is forwarded from the client.
TRANSPORT_HEADERS = {"host", "connection", "transfer-encoding"}


def run(name: str, timeout: int = 300) -> dict:
    f61.HOMES.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix="sr-", dir=f61.HOMES))
    try:
        return f61.f1_env.run_scenario(
            name,
            helper_source=f61.HELPER,
            timeout=timeout,
            extra_env={
                "DSH_HOME": str(home),
                "SR_SECRET": SECRET,
                "F1_PYTHON": str(f61.runtime_env.ensure(str(f61.f1_env.PINNED_PYTHON))),
                "F61_MOCK": str(f61.MOCK),
                "F61_MOCK_PYTHON": str(
                    f61.runtime_env.ensure(
                        str(f61.f1_env.PINNED_PYTHON), f61.runtime_env.TEST_SERVICE_LOCK
                    )
                ),
            },
        )
    finally:
        f61.f1_env._stop_leftovers(home)
        shutil.rmtree(home, ignore_errors=True)


def tool_error(function: str, text: str) -> str:
    return f"svc.ToolError: {function}: {text}"


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class ServiceRelayAuth(unittest.TestCase):
    """AC-1, AC-2, and the four relay errors of AC-3 on a runtime that keeps running."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("relayauth")
        cls.tools = cls.r["tools"]

    def test_ac1_without_the_header_the_scan_fails_with_a_readable_reason(self):
        (service,) = self.r["replies"]["withoutHeader"]["value"]["services"]
        self.assertEqual(service["scan"]["ok"], False)
        self.assertEqual(
            service["scan"]["error"], "cannot read the service: unauthorized"
        )

    def test_ac1_with_the_header_the_scan_and_the_call_succeed(self):
        reader = next(item for item in self.r["replies"]["withHeader"]["value"]["services"] if item["name"] == "reader")  # fmt: skip
        self.assertEqual(reader["scan"]["ok"], True)
        self.assertEqual(reader["headers"], [{"name": "Authorization", "set": True}])
        self.assertEqual(self.tools[0], f"{INFO}['answer to q', 'answer to q']")
        self.assertEqual(
            self.tools[1], tool_error("reader.fail", "failed on purpose: why")
        )

    def test_ac1_a_service_without_headers_works_beside_it(self):
        plain = next(item for item in self.r["replies"]["plain"]["value"]["services"] if item["name"] == "plain")  # fmt: skip
        self.assertEqual((plain["scan"]["ok"], plain["headers"]), (True, []))

    def test_ac1_a_missing_credential_fails_the_call_and_shows_missing(self):
        reader = next(item for item in self.r["replies"]["missingListing"] if item["name"] == "reader")  # fmt: skip
        self.assertEqual(reader["headers"], [{"name": "Authorization", "set": False}])
        self.assertEqual(self.tools[3], tool_error("reader.ask", "missing credential for header Authorization"))  # fmt: skip

    def test_ac3_removed_and_registered_again_reach_the_running_runtime(self):
        self.assertEqual(self.tools[4], tool_error("reader.ask", 'service "reader" is not registered'))  # fmt: skip
        self.assertEqual(
            self.tools[5],
            tool_error(
                "reader.ask",
                'service "reader" is not registered',
            ),  # fmt: skip
        )

    def test_ac3_an_unreachable_service(self):
        self.assertEqual(
            self.tools[6], tool_error("plain.ask", "cannot reach the service")
        )

    def test_ac3_the_service_sees_exactly_the_forwarding_rule(self):
        # R5: allowlist + the registered header + the relay's session header;
        # the rest is the upstream connection's own (Host is the service's address).
        requests = self.r["requests"]
        self.assertGreater(len(requests), 3)
        for request in requests:
            expected = {"accept", "content-type", "mcp-protocol-version", "mcp-method"}
            if request["method"] == "tools/call":
                expected.add("mcp-name")
            if request["authorization"]:
                expected.add("authorization")
            if request["session"] is not None:
                expected.add("x-watt-session-id")
            self.assertEqual(
                set(request["headers"]) - TRANSPORT_HEADERS, expected, request
            )
            self.assertNotEqual(request["host"], "relay")
        # The scan without the header sent none; every later request carried it.
        self.assertFalse(requests[0]["authorization"])
        self.assertTrue(all(request["authorization"] for request in requests[1:]))

    def test_r10_calls_carry_the_session_and_scans_do_not(self):
        calls = [
            request
            for request in self.r["requests"]
            if request["method"] == "tools/call"
        ]
        scans = [request for request in self.r["requests"] if request["method"] == "tools/list" and request["session"] is None]  # fmt: skip
        self.assertTrue(calls)
        self.assertTrue(scans)
        for request in calls:
            self.assertEqual(request["session"], self.r["sessionId"])

    def test_ac2_invariant_2_the_value_is_nowhere_on_the_runtime_side(self):
        self.assertEqual(self.r["leaks"], [])
        self.assertGreater(self.r["framesSeen"], 0)
        self.assertGreater(self.r["checkedPlaces"], 5)

    def test_ac2_the_check_flags_a_manifest_that_carries_the_header(self):
        (place,) = self.r["plantedLeaks"]
        self.assertTrue(place.startswith("services:manifests/"))


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class ServiceRelayTransfer(unittest.TestCase):
    """AC-3: a gzip response with a 20 KB header, and a request body over 16 MB."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("relaytransfer")

    def test_a_gzip_response_with_a_20_kb_header_is_read(self):
        self.assertEqual(self.r["scan"]["ok"], True)
        self.assertEqual(self.r["tools"][0], f"{INFO}answer to small")

    def test_a_request_body_over_16_mb_arrives(self):
        size = 17 * 1024 * 1024
        self.assertEqual(
            self.r["tools"][1], f"{INFO}[{size + len('answer to ')}, True]"
        )
        self.assertTrue(any(item > 16 * 1024 * 1024 for item in self.r["sizes"]))


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class ServiceRelaySession(unittest.TestCase):
    """AC-4: SESSION_ID is the session's id and stays; the code is shown as written."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("relaysession")

    def test_session_id_twice(self):
        session = self.r["sessionId"]
        self.assertEqual(self.r["tools"][0], f"{INFO}{session}")
        self.assertEqual(self.r["tools"][1], f"{INFO}[True, 'str', '{session}']")

    def test_the_logged_code_is_the_code_the_model_wrote(self):
        for cell in self.r["cells"]:
            self.assertIn(cell, self.r["codes"])
        for code in self.r["codes"]:
            self.assertNotIn("SESSION_ID =", code)


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class ServiceRelaySocket(unittest.TestCase):
    """AC-5: under /opt/wc, ours only, impostors and leftovers replaced, gone with the host."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("relaysocket")

    def test_the_socket_is_under_the_fixed_root_and_only_this_user_reaches_it(self):
        self.assertRegex(self.r["path"], r"^/opt/wc/relay-[0-9a-f]{12}\.sock$")
        self.assertTrue(self.r["isSocket"])
        self.assertTrue(self.r["ownerIsUs"])
        self.assertEqual((self.r["rootMode"], self.r["rootOwnerIsUs"]), ("700", True))

    def test_an_impostor_listener_is_replaced(self):
        self.assertEqual(self.r["scanThroughImpostorPath"]["ok"], True)

    def test_the_socket_leaves_with_the_host(self):
        self.assertTrue(self.r["goneAfterHost"])
        self.assertTrue(self.r["goneAgain"])

    def test_a_killed_hosts_leftover_is_replaced(self):
        self.assertEqual(self.r["leftover"], {"signal": "SIGKILL", "exists": True})
        self.assertEqual(self.r["scanAfterLeftover"]["ok"], True)


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class ServiceRelayCancel(unittest.TestCase):
    """AC-3: wait_for and a user stop end the upstream connection within 2 s."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("relaycancel")

    def test_a_wait_for_timeout_closes_upstream_within_2_seconds(self):
        first = self.r["tools"][0].split("\n")[0]
        timed_out_at = float(re.search(r"(\d+\.\d+)\]$", first).group(1)) * 1000
        after = [close - timed_out_at for close in self.r["closes"] if close >= timed_out_at - 100]  # fmt: skip
        self.assertTrue(after, self.r)
        self.assertLess(min(after), 2000)

    def test_a_user_stop_closes_upstream_within_2_seconds(self):
        stopped = self.r["stoppedAt"]
        after = [close - stopped for close in self.r["closes"] if close >= stopped]
        self.assertTrue(after, self.r)
        self.assertLess(min(after), 2000)


if __name__ == "__main__":
    unittest.main()
