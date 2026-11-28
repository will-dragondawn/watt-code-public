"""service-relay AC-6 (host side), R2/R3: header rules, one credential record per registration, no value outside the store."""

import json
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
SECRET = "Bearer SENTINEL-f6c1-ac6"

SCRIPT = r"""
const [dist, secret] = process.argv.slice(1)
const p = await import(`${dist}/runtime-protocol.js`)
const { RuntimeManager } = await import(`${dist}/runtime-manager.js`)
const { RegistryStore } = await import(`${dist}/runtime-registry.js`)
const { mkdtempSync, realpathSync, mkdirSync, readdirSync, rmSync } = await import('node:fs')
const { join } = await import('node:path')
const { tmpdir } = await import('node:os')
const made = []
const temp = (prefix) => { const dir = realpathSync(mkdtempSync(join(tmpdir(), prefix))); made.push(dir); return dir }

let stored = null
const storage = { async open(spec) { return { global: { get: () => stored ?? spec.global.initial, set: async (value) => { stored = JSON.parse(JSON.stringify(value)) } }, close: async () => {} } } }
const records = new Map()
const calls = []
const credentials = {
  failWrites: false,
  failDeletes: false,
  async readRecord(key) { calls.push(['read', key]); return records.get(key) },
  async modifyRecord(key, mutate) {
    calls.push(['modify', key])
    if (this.failWrites) throw new Error(`store down ${secret}`)
    const next = await mutate(records.get(key))
    records.set(key, JSON.parse(JSON.stringify(next)))
    return next
  },
  async deleteRecord(key) {
    calls.push(['delete', key])
    if (this.failDeletes) throw new Error(`store down ${secret}`)
    records.delete(key)
  },
}
const store = await RegistryStore.open(storage)
const manager = new RuntimeManager(store, { async confine() { throw new Error('no scan in this test') } }, credentials, {
  python: 'unused', scriptPath: '/unused/server.py', identityScriptPath: 'unused',
  dshHome: temp('sr-ac6-home-'), socketRoot: temp('sr-ac6-root-'),
})
const attempt = async (fn) => { try { return { ok: await fn() } } catch (error) { return { error: error.message, code: error.code } } }
const out = {}

out.problems = {
  good: p.headerProblems([{ name: 'Authorization', value: secret }, { name: 'X-Api-Key', value: 'a\tb c' }]),
  clientHeaders: p.headerProblems(['Host', 'content-type', 'Content-Length', 'ACCEPT', 'Connection', 'Transfer-Encoding', 'Mcp-Session-Id', 'mcp-x', 'MCP-Protocol-Version'].map(name => ({ name, value: 'v' }))),
  sessionHeader: p.headerProblems(['X-Watt-Session-Id', 'x-watt-session-id'].map(name => ({ name, value: 'v' }))),
  badNames: p.headerProblems(['', 'X Api', 'X:Y', 'Ä', 'a"b'].map(name => ({ name, value: 'v' }))),
  duplicate: p.headerProblems([{ name: 'Authorization', value: 'a' }, { name: 'authorization', value: 'b' }]),
  badValues: p.headerProblems(['', ' lead', 'trail ', '\tlead', 'smart “quote”', 'nbsp here', 'line\nbreak', 'del\x7f'].map((value, index) => ({ name: `X-${index}`, value }))),
}

out.added = await attempt(() => manager.addService('leantask', 'http://127.0.0.1:1/mcp', [{ name: 'Authorization', value: secret }], true))
const first = store.snapshot().services.leantask
out.first = first
out.recordsAfterAdd = Object.fromEntries(records)
out.keyOfFirst = p.credentialKeyOf(first.registrationId)

// Same name again: refused, the first registration's record untouched, no stray record left.
out.duplicateName = await attempt(() => manager.addService('leantask', 'http://127.0.0.1:2/mcp', [{ name: 'Authorization', value: 'Bearer other' }], true))
out.recordsAfterDuplicate = Object.fromEntries(records)

// A bad header is refused before anything is written.
calls.length = 0
out.badHeader = await attempt(() => manager.addService('other', 'http://127.0.0.1:3/mcp', [{ name: 'Authorization', value: `${secret} ` }], true))
out.callsForBadHeader = [...calls]

// The store refuses the write: nothing registered.
credentials.failWrites = true
out.storeDown = await attempt(() => manager.addService('down', 'http://127.0.0.1:4/mcp', [{ name: 'Authorization', value: secret }], true))
out.downRegistered = store.snapshot().services.down !== undefined
credentials.failWrites = false

// No headers: no record at all.
calls.length = 0
out.plain = await attempt(() => manager.addService('plain', 'http://127.0.0.1:5/mcp', [], true))
out.callsForPlain = calls.filter(([kind]) => kind !== 'read')

// Missing: the record disappears outside the plugin.
records.delete(out.keyOfFirst)
out.listingMissing = (await manager.listServices()).services
await credentials.modifyRecord(out.keyOfFirst, async () => ({ kind: 'grant', payload: { v: 1, headers: { authorization: secret } } }))
out.listingSet = (await manager.listServices()).services

// Remove and add again: a new registration with its own record; the old one is gone.
out.removed = await attempt(() => manager.removeService('leantask'))
out.recordsAfterRemove = Object.fromEntries(records)
out.again = await attempt(() => manager.addService('leantask', 'http://127.0.0.1:1/mcp', [{ name: 'Authorization', value: 'Bearer second' }], true))
out.second = store.snapshot().services.leantask
out.recordsAfterAgain = Object.fromEntries(records)
// Review finding: a failed credential delete is reported, not swallowed; the service is gone either way.
credentials.failDeletes = true
out.removeWithStoreDown = await attempt(() => manager.removeService('leantask'))
out.removedAnyway = store.snapshot().services.leantask === undefined
out.recordLeft = Object.keys(Object.fromEntries(records)).includes(p.credentialKeyOf(out.second.registrationId))
credentials.failDeletes = false
out.storedRegistry = stored

// Review finding: a relay that could not start (no socket root yet) starts once the root is there.
const missingRoot = join(temp('sr-ac6-late-'), 'wc')
const late = new RuntimeManager(await RegistryStore.open({ async open(spec) { let v = null; return { global: { get: () => v ?? spec.global.initial, set: async (x) => { v = x } }, close: async () => {} } } }), { async confine() { throw new Error('no scan in this test') } }, credentials, {
  python: 'unused', scriptPath: '/unused/server.py', identityScriptPath: 'unused',
  dshHome: temp('sr-ac6-late-home-'), socketRoot: missingRoot,
})
out.lateStart = await attempt(() => late.ensureRelay())
await late.addService('plain', 'http://127.0.0.1:6/mcp', [], true)
out.scanWithoutRoot = (await late.listServices()).services[0].scan.error
mkdirSync(missingRoot, { mode: 0o700 })
await late.scanServices()
out.scanWithRoot = (await late.listServices()).services[0].scan.error
out.relaySockets = readdirSync(missingRoot).filter(name => name.startsWith('relay-'))
late.dispose()
manager.dispose()
for (const dir of made) rmSync(dir, { recursive: true, force: true })
console.log(JSON.stringify(out))
"""


@unittest.skipUnless(
    (DIST / "runtime-manager.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class ServiceRelayHeadersUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        done = subprocess.run(
            ["node", "--input-type=module", "-e", SCRIPT, DIST.as_uri(), SECRET],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if done.returncode != 0:
            raise AssertionError(done.stderr)
        cls.raw = done.stdout
        cls.r = json.loads(done.stdout)

    def test_r2_good_rows_pass(self):
        self.assertEqual(self.r["problems"]["good"], [None, None])

    def test_r2_client_headers_are_refused_ignoring_case(self):
        for problem in self.r["problems"]["clientHeaders"]:
            self.assertIn("set by the client", problem)

    def test_r2_r10_the_relays_session_header_cannot_be_registered(self):
        for problem in self.r["problems"]["sessionHeader"]:
            self.assertIn("set by the relay to the caller's session id", problem)

    def test_r2_names_must_be_http_tokens(self):
        for problem in self.r["problems"]["badNames"]:
            self.assertIn("HTTP token", problem)

    def test_r2_duplicates_ignore_case(self):
        first, second = self.r["problems"]["duplicate"]
        self.assertIsNone(first)
        self.assertIn("already in this list", second)

    def test_r2_values(self):
        empty, *rest = self.r["problems"]["badValues"]
        self.assertIn("must not be empty", empty)
        for problem in rest:
            self.assertIn("visible ASCII", problem)

    def test_r2_a_bad_row_is_refused_before_anything_is_written(self):
        self.assertEqual(self.r["badHeader"]["code"], "BAD_REQUEST")
        self.assertTrue(self.r["badHeader"]["error"].startswith("header 1: "))
        self.assertEqual(self.r["callsForBadHeader"], [])

    def test_r3_one_record_per_registration_and_names_only_in_the_registry(self):
        first = self.r["first"]
        self.assertEqual(first["headers"], [{"name": "Authorization"}])
        key = self.r["keyOfFirst"]
        self.assertEqual(key, "watt-code/" + first["registrationId"].replace("_", "-"))
        self.assertEqual(
            self.r["recordsAfterAdd"],
            {
                key: {
                    "kind": "grant",
                    "payload": {"v": 1, "headers": {"authorization": SECRET}},
                }
            },
        )
        listing = self.r["added"]["ok"]["services"][0]
        self.assertEqual(listing["headers"], [{"name": "Authorization", "set": True}])

    def test_r3_a_second_add_under_the_same_name_leaves_the_first_record(self):
        self.assertIn("already registered", self.r["duplicateName"]["error"])
        self.assertEqual(self.r["recordsAfterDuplicate"], self.r["recordsAfterAdd"])

    def test_r3_a_failed_store_write_registers_nothing(self):
        self.assertEqual(
            self.r["storeDown"]["error"],
            "the header values could not be stored in the DSH credential store",
        )
        self.assertFalse(self.r["downRegistered"])

    def test_r3_no_headers_no_record(self):
        self.assertIn("ok", self.r["plain"])
        self.assertEqual(self.r["callsForPlain"], [])

    def test_r3_set_and_missing(self):
        def leantask(listing):
            return next(item for item in listing if item["name"] == "leantask")[
                "headers"
            ]

        self.assertEqual(
            leantask(self.r["listingMissing"]),
            [{"name": "Authorization", "set": False}],
        )
        self.assertEqual(
            leantask(self.r["listingSet"]), [{"name": "Authorization", "set": True}]
        )

    def test_r3_remove_deletes_only_its_own_record_and_a_new_add_gets_a_new_one(self):
        self.assertEqual(self.r["recordsAfterRemove"], {})
        second = self.r["second"]
        self.assertNotEqual(second["registrationId"], self.r["first"]["registrationId"])
        new_key = "watt-code/" + second["registrationId"].replace("_", "-")
        self.assertEqual(list(self.r["recordsAfterAgain"]), [new_key])

    def test_r3_a_failed_credential_delete_is_reported(self):
        failure = self.r["removeWithStoreDown"]
        self.assertEqual(failure["code"], "BAD_REQUEST")
        self.assertTrue(failure["error"].startswith('service "leantask" was removed, but its header values could not be deleted from the DSH credential store (record watt-code/sr1-'))  # fmt: skip
        self.assertTrue(self.r["removedAnyway"])
        self.assertTrue(self.r["recordLeft"])

    def test_r6_the_relay_starts_once_the_socket_root_is_fixed(self):
        self.assertIn("Ask the owner to run", self.r["lateStart"]["error"])
        self.assertTrue(self.r["scanWithoutRoot"].startswith("cannot read the service: the service relay is not running: socket directory "))  # fmt: skip
        self.assertIn("Ask the owner to run", self.r["scanWithoutRoot"])
        # With the root in place the relay starts; the scan then fails only at the stand-in sandbox.
        self.assertEqual(self.r["scanWithRoot"], "no scan in this test")
        self.assertEqual(len(self.r["relaySockets"]), 1)

    def test_invariant_2_the_value_appears_only_in_the_credential_records(self):
        outside = {
            key: value
            for key, value in self.r.items()
            if not key.startswith("records") and key != "problems"
        }
        self.assertNotIn("SENTINEL", json.dumps(outside))


if __name__ == "__main__":
    unittest.main()
