"""F6.2 AC-1/AC-3 unit: our own client (mcp_http.py), the stale check and the scan's failure digest.

The exchanges in tests/support/mcp_samples/ were recorded in the pre-verification
against the official MCP SDK 2.x; a stand-in for httpx2 replays them, so these
tests need neither httpx2 nor the network.
"""

import ast
import asyncio
import json
import sys
import types
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
RUNTIME = ROOT / "packages" / "runtime" / "watt_code_runtime"
SAMPLES = ROOT / "tests" / "support" / "mcp_samples"
sys.path.insert(0, str(RUNTIME))

import contract  # noqa: E402
import mcp_http  # noqa: E402
import service_client  # noqa: E402
import service_scan  # noqa: E402

# service-relay: every request goes to the relay socket, path /<service>/<registration>.
RELAY = "/opt/wc/relay-000000000000.sock"
URL = (
    RELAY,
    "rt1_12345678-1234-4123-8123-123456789abc",
    "reader",
    "sr1_11111111-1111-4111-8111-111111111111",
)
NAMES = ["ask", "summarize", "raw", "fail", "needs_input"]


class HTTPStatusError(Exception):
    pass


class FakeResponse:
    def __init__(self, status: int, content_type: str | None, body: str) -> None:
        self.status_code = status
        self.headers = {} if content_type is None else {"content-type": content_type}
        self.body = body

    async def aread(self) -> bytes:
        return self.body.encode()

    async def aiter_lines(self):
        for line in self.body.splitlines():
            yield line

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise HTTPStatusError(f"HTTP {self.status_code}")


class FakeHttpx2(types.ModuleType):
    """Stands in for httpx2: answers each POST with the next prepared response."""

    def __init__(self, responses: list[FakeResponse]) -> None:
        super().__init__("httpx2")
        self.responses = list(responses)
        self.requests: list[dict] = []
        self.clients: list[dict] = []
        self.transports: list[dict] = []
        outer = self

        class AsyncHTTPTransport:
            def __init__(self, **options) -> None:
                outer.transports.append(options)

        class Stream:
            async def __aenter__(self):
                return outer.responses.pop(0)

            async def __aexit__(self, *exc):
                return False

        class AsyncClient:
            def __init__(self, **options) -> None:
                outer.clients.append({key: value for key, value in options.items() if key != "transport"})  # fmt: skip

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def stream(self, method, url, *, json, headers):
                outer.requests.append({"method": method, "url": url, "body": json, "headers": headers})  # fmt: skip
                return Stream()

        self.AsyncClient = AsyncClient
        self.AsyncHTTPTransport = AsyncHTTPTransport


def samples(form: str) -> list[dict]:
    return json.loads((SAMPLES / f"{form}.json").read_text(encoding="utf-8"))


def replay(exchanges: list[dict]) -> FakeHttpx2:
    fake = FakeHttpx2(
        [
            FakeResponse(
                item["response"]["status"],
                item["response"]["content-type"],
                item["response"]["body"],
            )  # fmt: skip
            for item in exchanges
        ]
    )
    sys.modules["httpx2"] = fake
    return fake


def answer(body: str, content_type: str | None = "application/json", status: int = 200) -> FakeHttpx2:  # fmt: skip
    fake = FakeHttpx2([FakeResponse(status, content_type, body)])
    sys.modules["httpx2"] = fake
    return fake


def sent_headers(request: dict) -> dict:
    return {name.lower(): value for name, value in request["headers"].items()}


class Recorded(unittest.TestCase):
    """Both response forms of the recorded service give the same results from the same requests."""

    def tearDown(self) -> None:
        sys.modules.pop("httpx2", None)

    def test_list_tools_follows_every_page_and_returns_server_info(self) -> None:
        for form in ("json", "sse"):
            with self.subTest(form=form):
                recorded = samples(form)[:3]
                fake = replay(recorded)
                tools, meta = asyncio.run(mcp_http.list_tools(URL))
                info = meta[mcp_http.SERVER_INFO_KEY]
                self.assertEqual([tool["name"] for tool in tools], NAMES)
                self.assertIn("$defs", tools[0]["inputSchema"])
                self.assertEqual((info["title"], info["version"]), ("Mock Service", "0.3.1"))  # fmt: skip
                self.assertEqual(len(fake.requests), 3)
                for request, sample in zip(fake.requests, recorded):
                    self.assertEqual(request["method"], "POST")
                    self.assertEqual(request["body"], sample["request"]["body"])
                    wanted = {
                        name: value
                        for name, value in sample["request"]["headers"].items()
                        if name.startswith("mcp-") or name == "accept"
                    }
                    self.assertEqual(sent_headers(request), wanted)
                self.assertNotIn("mcp-name", sent_headers(fake.requests[0]))

    def test_one_call_is_one_request_on_a_client_without_a_timeout(self) -> None:
        for form in ("json", "sse"):
            with self.subTest(form=form):
                recorded = samples(form)[3]
                fake = replay([recorded])
                result = asyncio.run(mcp_http.call_tool(URL, "ask", {"question": "q"}))
                self.assertEqual(result["structuredContent"]["text"], "answer to q")
                self.assertFalse(result["isError"])
                self.assertEqual(len(fake.requests), 1)
                self.assertEqual(fake.requests[0]["body"], recorded["request"]["body"])
                self.assertEqual(sent_headers(fake.requests[0])["mcp-name"], "ask")
                self.assertEqual(fake.clients, [{"timeout": None}])
                # service-relay: one connection over the relay socket, to /<service>/<registration>.
                self.assertEqual(fake.transports, [{"uds": RELAY}])
                self.assertEqual(
                    fake.requests[0]["url"], f"http://relay/{URL[1]}/{URL[2]}/{URL[3]}"
                )

    def test_a_tool_error_is_a_result_not_an_exception(self) -> None:
        for form in ("json", "sse"):
            with self.subTest(form=form):
                replay([samples(form)[4]])
                result = asyncio.run(mcp_http.call_tool(URL, "fail", {"reason": "x"}))
                self.assertIs(result["isError"], True)
                self.assertEqual(result["content"][0]["text"], "failed on purpose: x")

    def test_input_required_and_a_protocol_error_raise_their_text(self) -> None:
        for form in ("json", "sse"):
            for index, text in (
                (5, "the service asked for more input, which is not supported"),
                (6, "Internal server error"),
            ):
                with self.subTest(form=form, text=text):
                    replay([samples(form)[index]])
                    with self.assertRaises(mcp_http.McpError) as raised:
                        asyncio.run(mcp_http.call_tool(URL, "x", {}))
                    self.assertEqual(str(raised.exception), text)


class Responses(unittest.TestCase):
    def tearDown(self) -> None:
        sys.modules.pop("httpx2", None)

    def call(self):
        return asyncio.run(mcp_http.call_tool(URL, "raw", {"text": "t"}))

    def test_event_stream_skips_comments_and_notifications_and_joins_data_lines(
        self,
    ) -> None:
        answer(
            ": ping\n\n"
            'event: message\ndata: {"jsonrpc":"2.0","method":"notifications/message","params":{}}\n\n'
            'data: {"jsonrpc":"2.0","id":1,\ndata: "result":{"content":[]}}\n\n',
            "text/event-stream; charset=utf-8",
        )
        self.assertEqual(self.call(), {"content": []})

    def test_event_stream_that_ends_without_a_response_fails(self) -> None:
        answer('data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n', "text/event-stream")  # fmt: skip
        with self.assertRaisesRegex(mcp_http.McpError, "ended without a response"):
            self.call()

    def test_a_missing_result_type_is_complete_and_an_unknown_one_is_refused(
        self,
    ) -> None:
        answer('{"jsonrpc":"2.0","id":1,"result":{"content":[]}}')
        self.assertEqual(self.call(), {"content": []})
        answer('{"jsonrpc":"2.0","id":1,"result":{"resultType":"later"}}')
        with self.assertRaisesRegex(mcp_http.McpError, 'unknown resultType "later"'):
            self.call()

    def test_an_error_body_wins_over_the_http_status(self) -> None:
        answer('{"jsonrpc":"2.0","id":1,"error":{"code":-32602,"message":"Unknown tool: raw"}}', status=400)  # fmt: skip
        with self.assertRaises(mcp_http.McpError) as raised:
            self.call()
        self.assertEqual(str(raised.exception), "Unknown tool: raw")

    def test_a_body_that_is_not_json_rpc_reports_the_http_status(self) -> None:
        answer("<html>Bad Gateway</html>", "text/html", status=502)
        with self.assertRaisesRegex(HTTPStatusError, "HTTP 502"):
            self.call()
        answer("[]")
        with self.assertRaisesRegex(mcp_http.McpError, "not a JSON-RPC response"):
            self.call()

    def test_a_name_that_is_not_plain_ascii_is_encoded_in_the_header(self) -> None:
        fake = answer('{"jsonrpc":"2.0","id":1,"result":{"content":[]}}')
        asyncio.run(mcp_http.call_tool(URL, "查", {}))
        self.assertEqual(sent_headers(fake.requests[0])["mcp-name"], "=?base64?5p+l?=")
        self.assertEqual(fake.requests[0]["body"]["params"]["name"], "查")

    def test_an_empty_cursor_is_still_a_next_page(self) -> None:
        fake = FakeHttpx2(
            [
                FakeResponse(
                    200,
                    "application/json",
                    '{"jsonrpc":"2.0","id":1,"result":{"tools":[{"name":"a"}],"nextCursor":""}}',
                ),  # fmt: skip
                FakeResponse(
                    200,
                    "application/json",
                    '{"jsonrpc":"2.0","id":1,"result":{"tools":[{"name":"b"}]}}',
                ),  # fmt: skip
            ]
        )
        sys.modules["httpx2"] = fake
        tools, meta = asyncio.run(mcp_http.list_tools(URL))
        self.assertEqual([tool["name"] for tool in tools], ["a", "b"])
        self.assertEqual(meta, {})
        self.assertEqual(fake.requests[1]["body"]["params"]["cursor"], "")


def tool(name: str, output: dict | None = None) -> dict:
    entry = {"name": name, "description": "d", "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}}}  # fmt: skip
    if output is not None:
        entry["outputSchema"] = output
    return entry


CONFLICT = [
    tool(
        "first",
        {
            "type": "object",
            "title": "Answer",
            "properties": {"text": {"type": "string"}},
        },
    ),  # fmt: skip
    tool(
        "second",
        {
            "type": "object",
            "title": "Answer",
            "properties": {"value": {"type": "integer"}},
        },
    ),  # fmt: skip
]


class StaleCheck(unittest.TestCase):
    """R4: every mismatch found after a failed call is reported, not only the first."""

    def setUp(self) -> None:
        self.listed: object = [tool("ask")]
        self.notified: list[str] = []

        async def list_tools(url: str):
            if isinstance(self.listed, Exception):
                raise self.listed
            return self.listed, {}

        self.real = mcp_http.list_tools
        mcp_http.list_tools = list_tools
        recorded = contract.digest(contract.build_catalog("reader", "", [tool("ask")]))
        service_client._services["reader"] = {"address": URL, "digest": recorded}
        service_client._on_stale = self.notified.append

    def tearDown(self) -> None:
        mcp_http.list_tools = self.real
        service_client._services.clear()

    def changed(self) -> bool:
        return asyncio.run(service_client.contract_changed("reader"))

    def test_same_contract_is_not_changed(self) -> None:
        self.assertFalse(self.changed())
        self.assertEqual(self.notified, [])

    def test_every_mismatch_notifies(self) -> None:
        self.listed = [tool("ask"), tool("more")]
        self.assertTrue(self.changed())
        self.assertTrue(self.changed())
        self.assertEqual(self.notified, ["reader", "reader"])

    def test_a_list_that_cannot_become_a_catalog_is_changed(self) -> None:
        self.listed = CONFLICT
        self.assertTrue(self.changed())
        self.assertEqual(self.notified, ["reader"])

    def test_a_failed_comparison_says_nothing(self) -> None:
        self.listed = OSError("connection refused")
        self.assertFalse(self.changed())
        self.assertEqual(self.notified, [])


class ScanFailureDigest(unittest.TestCase):
    """R5: a failed scan reports what it saw."""

    def setUp(self) -> None:
        self.real = mcp_http.list_tools

    def tearDown(self) -> None:
        mcp_http.list_tools = self.real

    def failure(self, listed: object) -> service_scan.ScanError:
        async def list_tools(url: str):
            if isinstance(listed, Exception):
                raise listed
            return listed, {}

        mcp_http.list_tools = list_tools
        with self.assertRaises(service_scan.ScanError) as raised:
            service_scan.scan("reader", URL, "/nonexistent/f62")
        return raised.exception

    def test_unreadable_service_has_no_digest(self) -> None:
        error = self.failure(OSError("connection refused"))
        self.assertEqual(str(error), "cannot read the service: connection refused")
        self.assertIsNone(error.digest)

    def test_a_list_that_cannot_become_a_catalog_is_the_unusable_contract(self) -> None:
        error = self.failure(CONFLICT)
        self.assertIn('type "Answer" is defined differently', str(error))
        self.assertEqual(error.digest, service_scan.UNUSABLE_CONTRACT)
        self.assertRegex(service_scan.UNUSABLE_CONTRACT, r"^[0-9a-f]{64}$")

    def test_a_failed_generation_carries_the_digest_of_the_catalog(self) -> None:
        # /nonexistent cannot be created, so generating fails after the catalog exists.
        real = service_scan._generate

        def broken(name, out, catalog, digest):
            raise service_scan.ScanError("the generator failed: boom")

        service_scan._generate = broken
        try:
            error = self.failure([tool("ask")])
        finally:
            service_scan._generate = real
        expected = contract.digest(contract.build_catalog("reader", "", [tool("ask")]))
        self.assertEqual(error.digest, expected)

    def test_main_prints_the_digest_of_a_failure(self) -> None:
        import contextlib
        import io

        async def list_tools(url: str):
            return CONFLICT, {}

        mcp_http.list_tools = list_tools
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            service_scan.main(["--relay", RELAY, "--name", "reader", "--registration", URL[3], "--out", "/nonexistent/f62"])  # fmt: skip
        result = json.loads(out.getvalue())
        # service-instructions R4: the list was read, so the line says what it handed out.
        self.assertEqual(sorted(result), ["digest", "error", "instructions", "ok"])
        self.assertIsNone(result["instructions"])
        self.assertIs(result["ok"], False)
        self.assertEqual(result["digest"], service_scan.UNUSABLE_CONTRACT)


class NoOfficialSdk(unittest.TestCase):
    """R1: the runtime side does not import the official SDK, and its environment does not hold it."""

    def test_the_three_files_do_not_import_mcp(self) -> None:
        for name in ("service_client.py", "service_scan.py", "mcp_http.py"):
            tree = ast.parse((RUNTIME / name).read_text(encoding="utf-8"))
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module.split(".")[0])
            self.assertFalse(imported & {"mcp", "mcp_types"}, name)

    def test_the_runtime_environment_has_httpx2_and_no_mcp(self) -> None:
        wanted = (ROOT / "packages" / "runtime" / "requirements.in").read_text().split()
        self.assertEqual(wanted, ["pydantic", "httpx2", "datamodel-code-generator"])
        lock = (ROOT / "packages" / "runtime" / "requirements.lock").read_text()
        locked = {line.split("==")[0] for line in lock.splitlines() if "==" in line and not line.startswith((" ", "#"))}  # fmt: skip
        self.assertIn("httpx2", locked)
        self.assertFalse(locked & {"mcp", "mcp-types", "starlette", "uvicorn"})


if __name__ == "__main__":
    unittest.main()
