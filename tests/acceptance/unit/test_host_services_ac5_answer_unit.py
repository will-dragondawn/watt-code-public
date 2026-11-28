"""host-services AC-5 unit (R5-R9): answerHost's results and fixed errors, and the relay's in-process answer for a host record."""

import json
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
R1 = "sr1_11111111-1111-4111-8111-111111111111"
R2 = "sr1_22222222-2222-4222-8222-222222222222"
BOUND = "rt1_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
UNBOUND = "rt1_bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"

SCRIPT = r"""
const [dist, R1, R2, BOUND, UNBOUND] = process.argv.slice(1)
const h = await import(`${dist}/host-services.js`)
const { ServiceRelay } = await import(`${dist}/service-relay.js`)
const http = await import('node:http')
const { mkdtempSync, realpathSync, rmSync } = await import('node:fs')
const { tmpdir } = await import('node:os')
const { join } = await import('node:path')
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))

const circular = {}; circular.self = circular
const seen = []
const texts = []
const slow = { started: 0, finished: 0 }
const fn = (name, handler) => ({ name, description: `does ${name}`, inputSchema: { type: 'object', properties: { text: { type: 'string' } } }, outputSchema: { type: 'object' }, handler })
const offer = {
  name: 'probe',
  description: 'a probe',
  functions: [
    fn('echo', async (args, context) => { seen.push(context); texts.push(args.text); return { text: args.text, session: context.sessionId } }),
    fn('boom', async () => { throw new Error('boom') }),
    fn('syncBoom', () => { throw new Error('sync boom') }),
    fn('throwString', async () => { throw 'plain string' }),
    fn('returnsNull', async () => null),
    fn('returnsArray', async () => [1, 2]),
    fn('returnsString', async () => 'text'),
    fn('returnsBigInt', async () => ({ n: 1n })),
    fn('returnsCircular', async () => circular),
    fn('badToJson', async () => ({ toJSON() { throw new Error('no json') } })),
    fn('slow', async () => { slow.started += 1; await sleep(600); slow.finished += 1; return { done: true } }),
  ],
}
const call = (name, args = {}, id = 7) => h.answerHost(offer, { jsonrpc: '2.0', id, method: 'tools/call', params: { name, arguments: args } }, { sessionId: 'ses-1' })
const out = { answers: {} }
out.answers.list = await h.answerHost(offer, { jsonrpc: '2.0', id: 1, method: 'tools/list', params: {} }, { sessionId: null })
for (const name of ['echo', 'boom', 'syncBoom', 'throwString', 'returnsNull', 'returnsArray', 'returnsString', 'returnsBigInt', 'returnsCircular', 'badToJson']) {
  out.answers[name] = await call(name, { text: 'hi' })
}
out.answers.unknown = await call('nope')
// Review P2: the text and structuredContent of one call come from one serialization.
let revision = 0
let toJsonCalls = 0
const snapOffer = {
  name: 'snap',
  description: 'snapshot checks',
  functions: [
    fn('getter', async () => ({ get revision() { revision += 1; return revision } })),
    fn('toJsonOnce', async () => ({ toJSON() { toJsonCalls += 1; if (toJsonCalls > 1) throw new Error('second read'); return { a: 1 } } })),
    fn('toJsonString', async () => ({ toJSON() { return 'text' } })),
  ],
}
const snap = name => h.answerHost(snapOffer, { jsonrpc: '2.0', id: 8, method: 'tools/call', params: { name, arguments: {} } }, { sessionId: null })
out.snapshot = { getter: await snap('getter'), toJsonOnce: await snap('toJsonOnce'), toJsonString: await snap('toJsonString') }
out.snapshot.getterJson = JSON.parse(JSON.stringify(out.snapshot.getter))
out.snapshot.toJsonOnceJson = JSON.parse(JSON.stringify(out.snapshot.toJsonOnce))
out.snapshot.revisionReads = revision
out.snapshot.toJsonCalls = toJsonCalls
out.answers.unsupported = await h.answerHost(offer, { jsonrpc: '2.0', id: 'x', method: 'prompts/list' }, { sessionId: null })
out.answers.bad = await Promise.all([
  null, [], 'text', {}, { method: 3 },
  { id: 4, method: 'tools/call' },
  { id: 4, method: 'tools/call', params: { arguments: {} } },
  { id: 4, method: 'tools/call', params: { name: 'echo' } },
  { id: 4, method: 'tools/call', params: { name: 'echo', arguments: [] } },
  { id: 4, method: 'tools/call', params: { name: 'echo', arguments: null } },
].map(body => h.answerHost(offer, body, { sessionId: null })))

// The relay: a host record is answered here, never forwarded.
let current = offer
const socketDir = realpathSync(mkdtempSync(join(tmpdir(), 'hs-ac5-')))
const records = {
  probe: { v: 3, kind: 'host', name: 'probe', registrationId: R1, addedAt: '2026-01-01T00:00:00.000Z', scan: null },
}
const relay = new ServiceRelay({
  service: name => records[name],
  headerValues: async () => { throw new Error('a host service has no credentials') },
  sessionOf: runtimeId => (runtimeId === BOUND ? 'ses-bound-1' : undefined),
  hostOffer: name => (name === 'probe' ? current : undefined),
}, join(socketDir, 'relay.sock'))
await relay.start()
const post = (path, payload, { abortAfter, holdBody } = {}) => new Promise((resolve) => {
  const req = http.request({ socketPath: relay.socketPath, path, method: 'POST', agent: false, headers: { 'content-type': 'application/json' } }, (res) => {
    const chunks = []
    res.on('data', chunk => chunks.push(chunk))
    res.on('end', () => { const text = Buffer.concat(chunks).toString('utf8'); resolve({ status: res.statusCode, type: res.headers['content-type'], body: JSON.parse(text) }) })
    res.on('error', error => resolve({ error: error.message }))
  })
  req.on('error', error => resolve({ error: error.message }))
  if (abortAfter !== undefined) setTimeout(() => { req.destroy(); resolve({ aborted: true }) }, abortAfter)
  if (holdBody !== undefined) { req.write(payload.slice(0, 5)); holdBody().then(() => req.end(payload.slice(5))) } else req.end(payload)
})
const rpc = (method, params, id = 'r1') => JSON.stringify({ jsonrpc: '2.0', id, method, params })
out.relay = {
  scanList: await post(`/probe/${R1}`, rpc('tools/list', {})),
  scanCall: await post(`/probe/${R1}`, rpc('tools/call', { name: 'echo', arguments: { text: 'scan' } })),
  boundCall: await post(`/${BOUND}/probe/${R1}`, rpc('tools/call', { name: 'echo', arguments: { text: 'bound' } })),
  unboundCall: await post(`/${UNBOUND}/probe/${R1}`, rpc('tools/call', { name: 'echo', arguments: { text: 'unbound' } })),
  notJson: await post(`/probe/${R1}`, '{"id": 3, nope'),
  registeredAgain: await post(`/probe/${R2}`, rpc('tools/list', {}, 'r9')),
  failing: await post(`/probe/${R1}`, rpc('tools/call', { name: 'boom', arguments: {} })),
  bigint: await post(`/probe/${R1}`, rpc('tools/call', { name: 'returnsBigInt', arguments: {} })),
}
// R5: the offer is looked up once the body has arrived.
out.relay.disposedInFlight = await post(`/probe/${R1}`, rpc('tools/call', { name: 'echo', arguments: { text: 'late' } }, 'r5'), {
  holdBody: async () => { await sleep(100); current = undefined; await sleep(100) },
})
current = offer
// Review P1: removed, or registered again (a new plugin offering the same name), while the body arrives.
const newcomer = []
const replacement = { ...offer, functions: [fn('echo', async (args) => { newcomer.push(args.text); return { text: args.text } })] }
out.relay.reregisteredInFlight = await post(`/probe/${R1}`, rpc('tools/call', { name: 'echo', arguments: { text: 'old runtime' } }, 'r6'), {
  holdBody: async () => { await sleep(100); records.probe = { ...records.probe, registrationId: R2 }; current = replacement; await sleep(100) },
})
const kept = { ...records.probe, registrationId: R1 }
records.probe = kept
current = offer
out.relay.removedInFlight = await post(`/probe/${R1}`, rpc('tools/call', { name: 'echo', arguments: { text: 'removed' } }, 'r7'), {
  holdBody: async () => { await sleep(100); delete records.probe; await sleep(100) },
})
out.newcomer = newcomer
records.probe = kept
current = offer
// R9: a client gone mid-call leaves the handler to finish; the relay keeps serving.
out.relay.abandoned = await post(`/probe/${R1}`, rpc('tools/call', { name: 'slow', arguments: {} }), { abortAfter: 150 })
await sleep(900)
out.slow = slow
out.relay.afterAbandon = await post(`/probe/${R1}`, rpc('tools/call', { name: 'echo', arguments: { text: 'still' } }))
out.seen = seen
out.texts = texts
await relay.close()
rmSync(socketDir, { recursive: true, force: true })
console.log(JSON.stringify(out))
"""


@unittest.skipUnless(
    (DIST / "host-services.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class HostServicesAnswerUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        done = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                DIST.as_uri(),
                R1,
                R2,
                BOUND,
                UNBOUND,
            ],  # fmt: skip
            capture_output=True,
            text=True,
            timeout=60,
        )
        if done.returncode != 0:
            raise AssertionError(done.stderr)
        cls.r = json.loads(done.stdout)
        cls.a = cls.r["answers"]

    def tool_error(self, answer):
        result = answer["result"]
        self.assertTrue(result["isError"])
        self.assertEqual(result["content"][0]["type"], "text")
        return result["content"][0]["text"]

    def rpc_error(self, answer):
        self.assertEqual(answer["error"]["code"], -32000)
        self.assertNotIn("result", answer)
        return answer["error"]["message"]

    def test_r6_tools_list_returns_every_function_and_server_info(self):
        result = self.a["list"]["result"]
        self.assertEqual(self.a["list"]["id"], 1)
        self.assertEqual(len(result["tools"]), 11)
        self.assertEqual(
            result["tools"][0],
            {
                "name": "echo",
                "description": "does echo",
                "inputSchema": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                },  # fmt: skip
                "outputSchema": {"type": "object"},
            },
        )
        self.assertNotIn("nextCursor", result)
        self.assertEqual(
            result["_meta"],
            {
                "io.modelcontextprotocol/serverInfo": {
                    "name": "probe",
                    "description": "a probe",
                }
            },  # fmt: skip
        )

    def test_r8_an_object_result_is_structured_content_and_its_json_text(self):
        result = self.a["echo"]["result"]
        self.assertEqual(
            result["structuredContent"], {"text": "hi", "session": "ses-1"}
        )
        self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])  # fmt: skip
        self.assertNotIn("isError", result)

    def test_r8_a_thrown_error_gives_its_message_without_stack(self):
        self.assertEqual(self.tool_error(self.a["boom"]), "boom")
        self.assertEqual(self.tool_error(self.a["syncBoom"]), "sync boom")
        self.assertEqual(
            self.tool_error(self.a["throwString"]), "the host service failed"
        )

    def test_r8_non_object_and_non_json_results(self):
        for name in ("returnsNull", "returnsArray", "returnsString"):
            self.assertEqual(self.tool_error(self.a[name]), "the host service returned a non-object result", name)  # fmt: skip
        for name in ("returnsBigInt", "returnsCircular", "badToJson"):
            self.assertEqual(self.tool_error(self.a[name]), "the host service returned a result that is not JSON", name)  # fmt: skip

    def test_r6_unknown_function_unsupported_method_and_bad_requests(self):
        self.assertEqual(self.rpc_error(self.a["unknown"]), 'unknown function "nope"')
        self.assertEqual(self.a["unknown"]["id"], 7)
        self.assertEqual(self.rpc_error(self.a["unsupported"]), 'method "prompts/list" is not supported')  # fmt: skip
        self.assertEqual(self.a["unsupported"]["id"], "x")
        for answer in self.a["bad"]:
            self.assertEqual(self.rpc_error(answer), "the request is not a valid host service request")  # fmt: skip

    def test_r5_the_relay_answers_a_host_record_in_process(self):
        relay = self.r["relay"]
        listed = relay["scanList"]
        self.assertEqual((listed["status"], listed["type"]), (200, "application/json"))
        self.assertEqual(listed["body"]["id"], "r1")
        self.assertEqual(len(listed["body"]["result"]["tools"]), 11)
        self.assertEqual(relay["failing"]["body"]["result"]["content"][0]["text"], "boom")  # fmt: skip
        self.assertTrue(relay["bigint"]["body"]["result"]["isError"])

    def test_r7_session_id_comes_from_the_binding_table(self):
        relay = self.r["relay"]
        self.assertIsNone(relay["scanCall"]["body"]["result"]["structuredContent"]["session"])  # fmt: skip
        self.assertEqual(relay["boundCall"]["body"]["result"]["structuredContent"]["session"], "ses-bound-1")  # fmt: skip
        self.assertIsNone(relay["unboundCall"]["body"]["result"]["structuredContent"]["session"])  # fmt: skip
        # The handler gets exactly { sessionId }.
        self.assertEqual(self.r["seen"][0], {"sessionId": "ses-1"})

    def test_r5_relay_errors(self):
        relay = self.r["relay"]
        self.assertEqual(
            relay["notJson"]["body"],
            {
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": -32000,
                    "message": "the request is not a valid host service request",
                },
            },  # fmt: skip
        )
        self.assertEqual(
            relay["registeredAgain"]["body"]["error"]["message"],
            'service "probe" was registered again; create a new runtime to use it',
        )
        self.assertEqual(relay["registeredAgain"]["body"]["id"], "r9")

    def test_r5_a_plugin_disposed_while_the_body_arrives_is_not_provided(self):
        answer = self.r["relay"]["disposedInFlight"]["body"]
        self.assertEqual(
            answer,
            {
                "jsonrpc": "2.0",
                "id": "r5",
                "error": {
                    "code": -32000,
                    "message": 'service "probe" is not provided by any plugin',
                },
            },  # fmt: skip
        )
        # The handler never ran for it.
        self.assertNotIn("late", self.r["texts"])
        self.assertIn("still", self.r["texts"])

    def test_review_p1_a_registration_changed_while_the_body_arrives_is_refused(self):
        again = self.r["relay"]["reregisteredInFlight"]["body"]
        self.assertEqual(again["id"], "r6")
        self.assertEqual(
            again["error"]["message"],
            'service "probe" was registered again; create a new runtime to use it',
        )
        removed = self.r["relay"]["removedInFlight"]["body"]
        self.assertEqual(
            (removed["id"], removed["error"]["message"]),
            ("r7", 'service "probe" is not registered'),
        )
        # Neither the new plugin's handler nor the old one ran.
        self.assertEqual(self.r["newcomer"], [])
        self.assertNotIn("old runtime", self.r["texts"])
        self.assertNotIn("removed", self.r["texts"])

    def test_review_p2_text_and_structured_content_come_from_one_read(self):
        snapshot = self.r["snapshot"]
        result = snapshot["getter"]["result"]
        self.assertEqual(result["content"][0]["text"], '{"revision":1}')
        self.assertEqual(result["structuredContent"], {"revision": 1})
        # Encoding the reply (as the relay does) reads nothing again.
        self.assertEqual(snapshot["getterJson"]["result"]["structuredContent"], {"revision": 1})  # fmt: skip
        self.assertEqual(snapshot["revisionReads"], 1)
        once = snapshot["toJsonOnceJson"]["result"]
        self.assertEqual((once["content"][0]["text"], once["structuredContent"]), ('{"a":1}', {"a": 1}))  # fmt: skip
        self.assertEqual(snapshot["toJsonCalls"], 1)
        # An object whose JSON is not an object is a non-object result.
        self.assertEqual(
            snapshot["toJsonString"]["result"]["content"][0]["text"],
            "the host service returned a non-object result",
        )

    def test_r9_a_gone_client_leaves_the_handler_to_finish(self):
        self.assertEqual(self.r["relay"]["abandoned"], {"aborted": True})
        self.assertEqual(self.r["slow"], {"started": 1, "finished": 1})
        self.assertEqual(
            self.r["relay"]["afterAbandon"]["body"]["result"]["structuredContent"][
                "text"
            ],
            "still",
        )


if __name__ == "__main__":
    unittest.main()
