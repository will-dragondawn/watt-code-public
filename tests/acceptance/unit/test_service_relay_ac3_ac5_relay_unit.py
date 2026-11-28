"""service-relay AC-3/AC-5 unit (R4-R6): the relay passes requests and responses through, answers its four errors itself, and owns its socket."""

import json
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
R1 = "sr1_11111111-1111-4111-8111-111111111111"
R2 = "sr1_22222222-2222-4222-8222-222222222222"
SECRET = "Bearer SENTINEL-relay-unit"

SCRIPT = r"""
const [dist, R1, R2, secret] = process.argv.slice(1)
const { ServiceRelay, relaySocketPath, RELAY_MESSAGES } = await import(`${dist}/service-relay.js`)
const http = await import('node:http')
const net = await import('node:net')
const { createHash } = await import('node:crypto')
const { mkdtempSync, writeFileSync, existsSync, lstatSync, realpathSync, rmSync } = await import('node:fs')
const { tmpdir } = await import('node:os')
const { spawnSync } = await import('node:child_process')
const { gzipSync, brotliCompressSync } = await import('node:zlib')
const { join } = await import('node:path')
const made = []
const temp = (prefix) => { const dir = realpathSync(mkdtempSync(join(tmpdir(), prefix))); made.push(dir); return dir }

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))
const seen = []
let hangClosedAt = null
const upstream = http.createServer((req, res) => {
  const chunks = []
  req.on('data', chunk => chunks.push(chunk))
  req.on('end', async () => {
    const body = Buffer.concat(chunks)
    seen.push({ path: req.url, headers: req.headers, sha: createHash('sha256').update(body).digest('hex') })
    if (req.url === '/json') { res.writeHead(200, { 'content-type': 'application/json', 'x-upstream': 'dropped' }); res.end('{"jsonrpc":"2.0","id":7,"result":{"ok":true}}') }
    else if (req.url === '/teapot') { res.writeHead(418, { 'content-type': 'application/json' }); res.end('{"jsonrpc":"2.0","id":7,"error":{"code":-1,"message":"short and stout"}}') }
    else if (req.url === '/sse') {
      res.writeHead(200, { 'content-type': 'text/event-stream' })
      res.write('data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n')
      await sleep(600)
      res.end('data: {"jsonrpc":"2.0","id":7,"result":{}}\n\n')
    } else if (req.url === '/hang') { res.on('close', () => { hangClosedAt = Date.now() }) }
    else if (req.url === '/gzip') { res.writeHead(200, { 'content-type': 'application/json', 'content-encoding': 'gzip' }); res.end(gzipSync('{"jsonrpc":"2.0","id":7,"result":{"zipped":true}}')) }
    else if (req.url === '/bighead') { res.writeHead(200, { 'content-type': 'application/json', 'x-big': 'h'.repeat(20 * 1024) }); res.end('{"jsonrpc":"2.0","id":7,"result":{"big":true}}') }
    else if (req.url.startsWith('/enc/')) {
      // /enc/<Content-Encoding as sent>: the body is encoded in that order where it can be.
      const coding = decodeURIComponent(req.url.slice(5))
      let payload = Buffer.from('{"jsonrpc":"2.0","id":7,"result":{"encoded":true}}')
      for (const step of coding.split(',').map(item => item.trim())) {
        if (step === 'gzip') payload = gzipSync(payload)
        else if (step === 'br') payload = brotliCompressSync(payload)
      }
      res.writeHead(200, { 'content-type': 'application/json', 'content-encoding': coding })
      res.end(payload)
    }
    else if (req.url === '/size') { res.writeHead(200, { 'content-type': 'application/json' }); res.end(JSON.stringify({ size: body.length })) }
  })
})
await new Promise(resolve => upstream.listen(0, '127.0.0.1', resolve))
const base = `http://127.0.0.1:${upstream.address().port}`
const closed = http.createServer(); await new Promise(resolve => closed.listen(0, '127.0.0.1', resolve))
const deadUrl = `http://127.0.0.1:${closed.address().port}/mcp`; closed.close()

const service = (name, path, registrationId, headers = []) => ({ v: 3, kind: 'url', name, registrationId, url: `${base}${path}`, headers, addedAt: '2026-01-01T00:00:00.000Z', scan: null })
const services = {
  json: service('json', '/json', R1, [{ name: 'Authorization' }]),
  teapot: service('teapot', '/teapot', R1),
  sse: service('sse', '/sse', R1),
  hang: service('hang', '/hang', R1),
  nokey: service('nokey', '/json', R1, [{ name: 'Authorization' }, { name: 'X-Api-Key' }]),
  dead: { ...service('dead', '', R1), url: deadUrl },
  gzip: service('gzip', '/gzip', R1),
  bighead: service('bighead', '/bighead', R1),
  size: service('size', '/size', R1),
}
for (const coding of ['constructor', 'toString', '__proto__', 'gzip, br', 'zstd']) services[`enc${coding.replace(/\W/g, '')}`] = service(`enc${coding.replace(/\W/g, '')}`, `/enc/${encodeURIComponent(coding)}`, R1)
// A credential read that takes 500 ms, against a service that counts its connections.
let slowConnections = 0
const slowServer = http.createServer((req, res) => { res.end('{}') })
slowServer.on('connection', () => { slowConnections += 1 })
await new Promise(resolve => slowServer.listen(0, '127.0.0.1', resolve))
services.slowcred = { ...service('slowcred', '', R1, [{ name: 'Authorization' }]), url: `http://127.0.0.1:${slowServer.address().port}/mcp` }
const BOUND = 'rt1_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
const UNBOUND = 'rt1_bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
const values = { [R1]: { authorization: secret } }
const registry = {
  service: name => services[name],
  headerValues: async record => {
    if (record.name === 'slowcred') await sleep(500)
    return record.name === 'nokey' ? { authorization: secret } : values[record.registrationId] ?? null
  },
  sessionOf: runtimeId => (runtimeId === BOUND ? 'ses-bound-1' : undefined),
}

const root = temp('sr-relay-')
const socketPath = relaySocketPath(root, '/some/dsh/home')
// A stale file and a live impostor listener both sit on the path before start (R6).
writeFileSync(socketPath, 'stale')
const relay = new ServiceRelay(registry, socketPath)
await relay.start()
const impostorRoot = temp('sr-relay-imp-')
const impostorPath = join(impostorRoot, 'relay.sock')
const impostor = net.createServer(socket => socket.end('impostor')); await new Promise(resolve => impostor.listen(impostorPath, resolve))
const second = new ServiceRelay(registry, impostorPath)
await second.start()

const body = Buffer.from(JSON.stringify({ jsonrpc: '2.0', id: 'req-9', method: 'tools/call', params: { name: 'x', arguments: { text: 'é\u0000🙂' } } }))
const post = (path, { headers = {}, method = 'POST', abortAfter, onChunk, socket = socketPath, payload = body } = {}) => new Promise((resolve) => {
  const started = Date.now()
  const req = http.request({ socketPath: socket, path, method, agent: false, headers: { 'content-type': 'application/json', accept: 'application/json, text/event-stream', ...headers } }, (res) => {
    const chunks = []
    const firstAt = []
    res.on('data', chunk => { chunks.push(chunk); firstAt.push(Date.now() - started) })
    res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, text: Buffer.concat(chunks).toString('utf8'), chunkTimes: firstAt, endAt: Date.now() - started }))
  })
  req.on('error', error => resolve({ error: error.message }))
  if (abortAfter !== undefined) setTimeout(() => { req.destroy(); resolve({ abortedAt: Date.now() }) }, abortAfter)
  req.end(payload)
})
const out = { bodySha: createHash('sha256').update(body).digest('hex'), socketPath }
out.json = await post(`/json/${R1}`, { headers: { authorization: 'client-own', 'x-other': 'drop', 'MCP-Protocol-Version': '2026-07-28', 'Mcp-Method': 'tools/call', 'Mcp-Name': 'x', 'mcp-session-id': 'drop' } })
out.jsonUpstream = seen.at(-1)
// R10: the session comes from the binding table; the client's own header of that name never goes on.
const protocolHeaders = { 'MCP-Protocol-Version': '2026-07-28', 'Mcp-Method': 'tools/call', 'Mcp-Name': 'x', 'Accept-Encoding': 'gzip', 'X-Watt-Session-Id': 'forged' }
out.bound = await post(`/${BOUND}/json/${R1}`, { headers: protocolHeaders })
out.boundUpstream = seen.at(-1).headers
await post(`/${UNBOUND}/json/${R1}`, { headers: protocolHeaders })
out.unboundUpstream = seen.at(-1).headers
await post(`/json/${R1}`, { headers: protocolHeaders })
out.scanUpstream = seen.at(-1).headers
// Bodies are streamed with no size limit; compressed and large-headed responses come back readable.
const big = Buffer.alloc(17 * 1024 * 1024, 'a')
out.bigSize = JSON.parse((await post(`/${BOUND}/size/${R1}`, { payload: big })).text).size
out.bigSha = [seen.at(-1).sha, createHash('sha256').update(big).digest('hex')]
out.gzip = await post(`/${BOUND}/gzip/${R1}`)
out.bighead = await post(`/${BOUND}/bighead/${R1}`)
// Review findings: an inherited key as Content-Encoding must not reach the host process; layered codings decode.
out.encodings = {}
for (const name of Object.keys(services).filter(key => key.startsWith('enc'))) out.encodings[name] = await post(`/${name}/${R1}`)
out.aliveAfterEncodings = (await post(`/teapot/${R1}`)).status
// A client that goes away while the credentials are read: no connection to the service at all.
await post(`/slowcred/${R1}`, { abortAfter: 100 })
await sleep(1000)
out.slowConnections = slowConnections
// A refused request keeps its id however large it is, for the relay's own errors and an unreachable service.
const large = Buffer.from(JSON.stringify({ jsonrpc: '2.0', id: 23, method: 'tools/call', params: { name: 'x', arguments: { text: 'y'.repeat(256 * 1024) } } }))
out.largeRefused = JSON.parse((await post(`/gone/${R1}`, { payload: large })).text).id
out.largeUnreachable = JSON.parse((await post(`/dead/${R1}`, { payload: large })).text).id
out.teapot = await post(`/teapot/${R1}`)
out.sse = await post(`/sse/${R1}`)
const abort = await post(`/hang/${R1}`, { abortAfter: 300 })
for (let i = 0; i < 40 && hangClosedAt === null; i++) await sleep(50)
out.hangCloseDelayMs = hangClosedAt === null ? null : hangClosedAt - abort.abortedAt
out.notRegistered = await post(`/gone/${R1}`)
out.registeredAgain = await post(`/json/${R2}`)
out.missing = await post(`/nokey/${R1}`)
out.unreachable = await post(`/dead/${R1}`)
out.get = await post(`/json/${R1}`, { method: 'GET' })
out.badPath = await post('/json')
out.messages = { notRegistered: RELAY_MESSAGES.notRegistered('gone'), registeredAgain: RELAY_MESSAGES.registeredAgain('json'), missing: RELAY_MESSAGES.missingCredential('X-Api-Key'), unreachable: RELAY_MESSAGES.unreachable }
out.replacedStale = lstatSync(socketPath).isSocket()
out.replacedImpostor = await post(`/teapot/${R1}`, { socket: impostorPath })
await relay.close(); await second.close(); impostor.close()
out.goneAfterClose = !existsSync(socketPath)
// An old relay that closes after a new one took the path (a reload in one process) leaves the new socket alone.
const raceRoot = temp('sr-relay-race-')
const racePath = join(raceRoot, 'relay.sock')
const older = new ServiceRelay(registry, racePath)
await older.start()
const newer = new ServiceRelay(registry, racePath)
await newer.start()
await older.close()
out.newerSurvivesOlderClose = existsSync(racePath) ? (await post(`/teapot/${R1}`, { socket: racePath })).status : null
await newer.close()
out.raceGone = !existsSync(racePath)
// A host process that exits without disposing still removes its socket.
const exitPath = join(root, 'exit.sock')
const child = spawnSync(process.execPath, ['--input-type=module', '-e', `const { ServiceRelay } = await import(${JSON.stringify(`${dist}/service-relay.js`)}); await new ServiceRelay({ service: () => undefined, headerValues: async () => null }, ${JSON.stringify(exitPath)}).start(); console.log('up'); process.exit(0)`], { encoding: 'utf8' })
out.exitChild = child.stdout.trim()
out.goneAfterExit = !existsSync(exitPath)
out.pathShape = relaySocketPath('/opt/wc', '/some/dsh/home')
out.seenHeaders = seen.map(item => item.headers)
upstream.close(); slowServer.close()
for (const dir of made) rmSync(dir, { recursive: true, force: true })
console.log(JSON.stringify(out))
"""


@unittest.skipUnless(
    (DIST / "service-relay.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class ServiceRelayUnit(unittest.TestCase):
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
                SECRET,
            ],  # fmt: skip
            capture_output=True,
            text=True,
            timeout=60,
        )
        if done.returncode != 0:
            raise AssertionError(done.stderr)
        cls.r = json.loads(done.stdout)

    def error_of(self, name):
        reply = self.r[name]
        self.assertEqual(reply["status"], 200, name)
        self.assertEqual(reply["headers"]["content-type"], "application/json", name)
        return json.loads(reply["text"])

    def test_r5_the_body_reaches_the_service_byte_for_byte(self):
        self.assertEqual(self.r["jsonUpstream"]["sha"], self.r["bodySha"])

    def test_r5_only_protocol_headers_and_registered_headers_are_forwarded(self):
        headers = self.r["jsonUpstream"]["headers"]
        # The registered header wins over the client's own.
        self.assertEqual(headers["authorization"], SECRET)
        self.assertEqual(headers["mcp-protocol-version"], "2026-07-28")
        self.assertEqual(
            (headers["mcp-method"], headers["mcp-name"]), ("tools/call", "x")
        )
        self.assertEqual(headers["content-type"], "application/json")
        self.assertNotIn("x-other", headers)
        self.assertNotIn("mcp-session-id", headers)
        # Host and the length framing are the upstream connection's own, not the client's.
        self.assertTrue(headers["host"].startswith("127.0.0.1:"))
        self.assertNotIn("content-length", headers)
        self.assertEqual(
            set(headers)
            - {
                "authorization",
                "mcp-protocol-version",
                "mcp-method",
                "mcp-name",
                "content-type",
                "accept",
            },  # fmt: skip
            {"host", "connection", "transfer-encoding"},
        )

    def test_r5_the_forwarded_headers_are_exactly_the_rule(self):
        # Allowlist + registered + the relay's session header; the rest is the
        # upstream connection's own framing (Host is the service's address).
        self.assertEqual(
            set(self.r["boundUpstream"]),
            {
                "accept",
                "content-type",
                "mcp-protocol-version",
                "mcp-method",
                "mcp-name",
                "authorization",
                "x-watt-session-id",
            }  # fmt: skip
            | {"host", "connection", "transfer-encoding"},
        )
        self.assertNotIn("accept-encoding", self.r["boundUpstream"])

    def test_r10_the_session_header_comes_from_the_binding_only(self):
        self.assertEqual(self.r["bound"]["status"], 200)
        self.assertEqual(self.r["boundUpstream"]["x-watt-session-id"], "ses-bound-1")
        # Not bound, or a scan: no header, and the client's own is not forwarded.
        self.assertNotIn("x-watt-session-id", self.r["unboundUpstream"])
        self.assertNotIn("x-watt-session-id", self.r["scanUpstream"])

    def test_r5_a_body_over_16_mb_arrives_unchanged(self):
        self.assertEqual(self.r["bigSize"], 17 * 1024 * 1024)
        first, second = self.r["bigSha"]
        self.assertEqual(first, second)

    def test_r5_a_compressed_response_comes_back_decoded(self):
        gzip = self.r["gzip"]
        self.assertEqual(gzip["status"], 200)
        self.assertEqual(
            gzip["text"], '{"jsonrpc":"2.0","id":7,"result":{"zipped":true}}'
        )
        self.assertNotIn("content-encoding", gzip["headers"])

    def test_an_inherited_key_as_content_encoding_is_passed_through_and_the_host_lives(
        self,
    ):
        for name in ("encconstructor", "enctoString", "enc__proto__"):
            reply = self.r["encodings"][name]
            self.assertEqual(reply["status"], 200, name)
            self.assertIn('"encoded":true', reply["text"], name)
        self.assertEqual(self.r["aliveAfterEncodings"], 418)

    def test_layered_codings_are_undone_in_reverse_order(self):
        reply = self.r["encodings"]["encgzipbr"]
        self.assertEqual(
            reply["text"], '{"jsonrpc":"2.0","id":7,"result":{"encoded":true}}'
        )
        self.assertNotIn("content-encoding", reply["headers"])

    def test_an_unknown_coding_goes_on_as_sent(self):
        # As fetch does: the body is passed on undecoded (here it was never encoded).
        self.assertIn('"encoded":true', self.r["encodings"]["enczstd"]["text"])

    def test_a_client_gone_during_the_credential_read_makes_no_call(self):
        self.assertEqual(self.r["slowConnections"], 0)

    def test_a_large_refused_request_keeps_its_id(self):
        self.assertEqual((self.r["largeRefused"], self.r["largeUnreachable"]), (23, 23))

    def test_r5_a_20_kb_response_head_is_read(self):
        bighead = self.r["bighead"]
        self.assertEqual((bighead["status"], bighead["text"]), (200, '{"jsonrpc":"2.0","id":7,"result":{"big":true}}'))  # fmt: skip
        self.assertNotIn("x-big", bighead["headers"])

    def test_r5_only_status_and_content_type_come_back(self):
        for name in ("json", "gzip", "bound"):
            extra = set(self.r[name]["headers"]) - {"content-type", "date", "connection", "transfer-encoding", "keep-alive"}  # fmt: skip
            self.assertEqual(extra, set(), name)

    def test_r5_status_type_and_body_come_back_unchanged(self):
        self.assertEqual(self.r["json"]["status"], 200)
        self.assertEqual(
            self.r["json"]["text"], '{"jsonrpc":"2.0","id":7,"result":{"ok":true}}'
        )
        self.assertNotIn("x-upstream", self.r["json"]["headers"])
        self.assertEqual(self.r["teapot"]["status"], 418)
        self.assertIn("short and stout", self.r["teapot"]["text"])

    def test_r5_an_event_stream_is_passed_on_as_it_arrives(self):
        sse = self.r["sse"]
        self.assertEqual(sse["headers"]["content-type"], "text/event-stream")
        self.assertIn("notifications/progress", sse["text"])
        self.assertIn('"id":7', sse["text"])
        # The first event arrived well before the stream ended (the service waits 600 ms between them).
        self.assertLess(sse["chunkTimes"][0], sse["endAt"] - 400)

    def test_r5_a_client_that_goes_away_drops_the_upstream_call(self):
        self.assertIsNotNone(self.r["hangCloseDelayMs"])
        self.assertLess(self.r["hangCloseDelayMs"], 2000)

    def test_r4_the_four_own_errors_carry_the_request_id_and_fixed_text(self):
        expected = {
            "notRegistered": 'service "gone" is not registered',
            "registeredAgain": 'service "json" was registered again; create a new runtime to use it',
            "missing": "missing credential for header X-Api-Key",
            "unreachable": "cannot reach the service",
        }
        for name, message in expected.items():
            self.assertEqual(
                self.error_of(name),
                {
                    "jsonrpc": "2.0",
                    "id": "req-9",
                    "error": {"code": -32000, "message": message},
                },
                name,
            )
            self.assertEqual(self.r["messages"][name], message)

    def test_other_methods_and_paths(self):
        self.assertEqual(self.r["get"]["status"], 405)
        self.assertEqual(self.r["badPath"]["status"], 404)

    def test_r6_the_socket_replaces_what_was_there_and_leaves_with_the_host(self):
        self.assertTrue(self.r["replacedStale"])
        self.assertEqual(self.r["replacedImpostor"]["status"], 418)
        self.assertTrue(self.r["goneAfterClose"])
        self.assertEqual(self.r["exitChild"], "up")
        self.assertTrue(self.r["goneAfterExit"])

    def test_r6_a_closing_relay_does_not_remove_a_newer_relays_socket(self):
        self.assertEqual(self.r["newerSurvivesOlderClose"], 418)
        self.assertTrue(self.r["raceGone"])

    def test_r6_one_socket_per_dsh_home_under_the_root(self):
        self.assertRegex(self.r["pathShape"], r"^/opt/wc/relay-[0-9a-f]{12}\.sock$")

    def test_invariant_2_the_value_reaches_only_the_service(self):
        replies = {
            key: value
            for key, value in self.r.items()
            if key not in ("jsonUpstream", "seenHeaders")
            and not key.endswith("Upstream")
        }
        self.assertNotIn("SENTINEL", json.dumps(replies))


if __name__ == "__main__":
    unittest.main()
