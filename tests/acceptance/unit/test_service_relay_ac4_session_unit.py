"""service-relay AC-4 unit (R7/R8): control protocol v5, SESSION_ID, and the system prompt line.

The first execute sets SESSION_ID; later executes leave it alone (even after
the model rebinds the name); an execute from another session is refused as an
internal error. A frame without sessionId, and every v4 frame, is refused; the
host refuses a v4 runtime's frames, so such a runtime is unreachable.
"""

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
sys.path.insert(0, str(ROOT / "packages" / "runtime" / "tests" / "development" / "unit"))  # fmt: skip
import test_server_protocol as protocol  # noqa: E402

RUNTIME = "rt1_12345678-1234-4123-8123-123456789abc"
SESSION_LINE = re.search(
    r"## system prompt.*?```\n(SESSION_ID: .*?)\n```",
    (ROOT / "tests" / "acceptance" / "sketches" / "service-relay.md").read_text(),
    re.S,
).group(1)


class ServiceRelaySessionRuntimeUnit(protocol.RuntimeCase):
    def execute(self, client, code: str, **fields) -> dict:
        return client.request("execute", executionId=protocol.execution_id(), code=code, **fields)  # fmt: skip

    def shown(self, reply: dict) -> str:
        return reply["result"]["outputs"][0]["text"]

    def test_the_first_execute_sets_it_and_later_ones_keep_it(self):
        client = self.handshaken()
        first = self.execute(client, "show_to_llm(SESSION_ID, size=100)")
        self.assertEqual(self.shown(first), f"🔵 [INFO] {protocol.SESSION_ID}")
        again = self.execute(client, "show_to_llm(type(SESSION_ID).__name__ + ' ' + SESSION_ID, size=100)")  # fmt: skip
        self.assertEqual(self.shown(again), f"🔵 [INFO] str {protocol.SESSION_ID}")

    def test_a_rebinding_by_the_model_is_not_undone(self):
        client = self.handshaken()
        self.execute(client, "SESSION_ID = 'mine'")
        reply = self.execute(client, "show_to_llm(SESSION_ID, size=100)")
        self.assertEqual(self.shown(reply), "🔵 [INFO] mine")

    def test_another_session_is_refused_as_an_internal_error(self):
        client = self.handshaken()
        self.execute(client, "kept = 1")
        reply = self.execute(client, "kept = 2", sessionId="another-session")
        self.assertEqual(reply["result"]["outcome"]["kind"], "internal_error")
        # The cell did not run, and the runtime keeps serving its own session.
        check = self.execute(client, "show_to_llm(kept, size=10)")
        self.assertEqual(self.shown(check), "🔵 [INFO] 1")

    def test_a_frame_without_a_session_id_is_refused(self):
        client = self.handshaken()
        for value in (None, "", 7):
            with self.subTest(value=value):
                fields = {} if value is None else {"sessionId": value}
                request_id = protocol.execution_id()
                frame = {
                    "v": 7,
                    "requestId": request_id,
                    "runtimeId": self.runtime.id,
                    "type": "execute",
                    "services": [],
                    "executionId": protocol.execution_id(),
                    "code": "1",
                    "showMaxBytes": protocol.DEFAULT_SHOW_MAX_BYTES,
                    **fields,
                }
                client.send_frame(frame)
                reply = client.wait_for(lambda item: item.get("requestId") == request_id, "the refusal")  # fmt: skip
                self.assertEqual((reply["type"], reply["code"]), ("error", "BAD_FRAME"))

    def test_a_v4_frame_is_refused(self):
        client = self.connect()
        client.send_frame({"v": 4, "requestId": "r1", "runtimeId": self.runtime.id, "type": "hello"})  # fmt: skip
        reply = client.wait_for(
            lambda item: item.get("requestId") == "r1", "the refusal"
        )
        self.assertEqual(reply["code"], "VERSION_UNSUPPORTED")


HOST_SCRIPT = r"""
const [path, runtimeId] = process.argv.slice(1)
const p = await import(path)
const attempt = fn => { try { return { ok: fn() } } catch (error) { return { error: error.message } } }
console.log(JSON.stringify({
  version: p.RUNTIME_PROTOCOL_VERSION,
  v4Response: attempt(() => p.parseResponseFrame({ v: 4, requestId: 'r', runtimeId, type: 'ok' }, 'r', runtimeId)),
  v4Event: attempt(() => p.parseEventFrame({ v: 4, requestId: null, runtimeId, type: 'service_stale', service: 'x' }, runtimeId)),
  v5Response: attempt(() => p.parseResponseFrame({ v: 5, requestId: 'r', runtimeId, type: 'ok' }, 'r', runtimeId)),
  currentResponse: attempt(() => p.parseResponseFrame({ v: p.RUNTIME_PROTOCOL_VERSION, requestId: 'r', runtimeId, type: 'ok' }, 'r', runtimeId)),
}))
"""


@unittest.skipUnless(
    (DIST / "index.js").is_file(), "plugin artifacts are missing; run scripts/build.py"
)
class ServiceRelaySessionHostUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        done = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                HOST_SCRIPT,
                (DIST / "runtime-protocol.js").as_uri(),
                RUNTIME,
            ],  # fmt: skip
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        cls.r = json.loads(done.stdout)
        prompt = subprocess.run(
            [
                "node",
                "-e",
                "import(process.argv[1]).then(m => console.log(JSON.stringify(m.SYSTEM_PROMPT)))",
                (DIST / "index.js").as_uri(),
            ],  # fmt: skip
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        cls.prompt = json.loads(prompt.stdout)

    def test_r7_the_host_speaks_one_version_only(self):
        # service-relay moved the protocol to 5; image-context moved it to 6 and refuses 5.
        self.assertEqual(self.r["version"], 7)
        self.assertIn("ok", self.r["currentResponse"])
        for name in ("v4Response", "v4Event", "v5Response"):
            self.assertIn("unsupported version", self.r[name]["error"], name)

    def test_r7_the_execute_frame_carries_the_session(self):
        # The one place the host builds an execute frame passes the session it runs for.
        source = (
            ROOT / "packages" / "dsh-plugin" / "src" / "runtime-socket.ts"
        ).read_text()
        self.assertIn(
            "{ type: 'execute', executionId, code, showMaxBytes, sessionId, services }", source
        )
        manager = (
            ROOT / "packages" / "dsh-plugin" / "src" / "runtime-manager.ts"
        ).read_text()
        self.assertIn(
            "connection.execute(executionId, code, showMaxBytes, sessionId, allowedServices(", manager
        )

    def test_r8_the_prompt_line_ends_the_function_list(self):
        self.assertEqual(self.prompt.count(SESSION_LINE), 1)
        functions = self.prompt[self.prompt.index("# FUNCTIONS\n") : self.prompt.index("\n# RULES\n")]  # fmt: skip
        self.assertIn("\n\n" + SESSION_LINE + "\n\n", functions)
        # It comes after the last function entry, svc_bg.
        self.assertLess(functions.index("svc_bg(coro"), functions.index(SESSION_LINE))


if __name__ == "__main__":
    unittest.main()
