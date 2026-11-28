"""host-services AC-4 unit (R1, R3, R10): offer rules, the v4 -> v5 registry, kind checks, addHostService, listServices offers and removeService."""

import json
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
RUNTIME = "rt1_12345678-1234-4123-8123-123456789abc"
A = "a" * 64
R1 = "sr1_11111111-1111-4111-8111-111111111111"
R2 = "sr1_22222222-2222-4222-8222-222222222222"

SCRIPT = r"""
const [dist, runtimeId, A, R1, R2] = process.argv.slice(1)
const p = await import(`${dist}/runtime-protocol.js`)
const h = await import(`${dist}/host-services.js`)
const { RuntimeManager } = await import(`${dist}/runtime-manager.js`)
const { RegistryStore } = await import(`${dist}/runtime-registry.js`)
const { mkdtempSync, realpathSync, rmSync } = await import('node:fs')
const { tmpdir } = await import('node:os')
const { join } = await import('node:path')

const sync = fn => { try { return { ok: fn() } } catch (error) { return { error: error.message } } }
const attempt = async (fn) => { try { return { ok: await fn() } } catch (error) { return { error: error.message, code: error.code } } }
const fn = name => ({ name, description: name, inputSchema: { type: 'object' }, outputSchema: { type: 'object' }, handler: async () => ({}) })
const offer = (name, functions = [fn('echo')], description = `the ${name} service`) => ({ name, description, functions })
const out = {}

// R1: the offer rules.
const offers = new h.HostOffers()
let changes = 0
offers.subscribe(() => { changes += 1 })
const disposeProbe = offers.offer(offer('probe'))
out.offerRules = {
  again: sync(() => offers.offer(offer('probe'))),
  badNames: ['Probe', '_x', 'a-b', 'class', 'help', ''].map(name => sync(() => offers.offer(offer(name)))),
  duplicate: sync(() => offers.offer(offer('dup', [fn('send'), fn('send')]))),
  // Two names that become one Python name are the scan's to refuse, not the offer's.
  nearDuplicate: sync(() => { offers.offer(offer('near', [fn('send-msg'), fn('send_msg')])); return true }),
}
out.offersListed = offers.list()
const disposeLater = () => disposeProbe()
disposeLater()
disposeLater()
out.offersAfterDispose = { get: offers.get('probe') === undefined, list: offers.list().map(item => item.name) }
// A new offer of the name after dispose works, and the first dispose no longer touches it.
const second = offers.offer(offer('probe'))
disposeProbe()
out.secondSurvivesOldDispose = offers.get('probe') !== undefined
second()
out.changes = changes
// Review P3: the name is fixed at registration; renaming the plugin's object changes nothing.
const renamed = new h.HostOffers()
const chat = offer('chat')
const disposeChat = renamed.offer(chat)
chat.name = 'team'
out.renamed = { list: renamed.list().map(item => item.name), getChat: renamed.get('chat')?.name ?? null, getTeam: renamed.get('team') === undefined }
disposeChat()
out.renamed.afterDispose = { getChat: renamed.get('chat') === undefined, list: renamed.list() }

// R10: registry versions and kinds.
const at = '2026-01-01T00:00:00.000Z'
const scanOk = { at, ok: true, digest: A, functions: 2, title: null, version: null }
const runtime = { v: 4, id: runtimeId, cwd: '/w', createdAt: at, state: 'in-use', process: null, services: { reader: { registrationId: R1, digest: A } } }
const v4 = {
  v: 4,
  runtimes: { [runtimeId]: runtime },
  bindings: { s1: { v: 2, sessionId: 's1', runtimeId, pending: [] } },
  services: { reader: { v: 2, name: 'reader', registrationId: R1, url: 'http://h/mcp', headers: [{ name: 'Authorization' }], addedAt: at, scan: scanOk } },
}
const host = { v: 3, kind: 'host', name: 'probe', registrationId: R2, addedAt: at, scan: null }
const v5 = (services) => ({ v: 5, runtimes: {}, bindings: {}, services })
const readOnce = sync(() => p.parseRegistry(v4))
out.v4 = readOnce
out.v4Reread = sync(() => p.parseRegistry(JSON.parse(JSON.stringify(readOnce.ok))))
out.kinds = {
  host: sync(() => p.parseRegistry(v5({ probe: host }))),
  unknownKind: sync(() => p.parseRegistry(v5({ probe: { ...host, kind: 'mcp' } }))),
  noKind: sync(() => p.parseRegistry(v5({ reader: { ...host, kind: undefined } }))),
  hostWithUrl: sync(() => p.parseRegistry(v5({ probe: { ...host, url: 'http://h/mcp' } }))),
  hostWithHeaders: sync(() => p.parseRegistry(v5({ probe: { ...host, headers: [] } }))),
  hostBadName: sync(() => p.parseRegistry(v5({ 'a-b': { ...host, name: 'a-b' } }))),
  hostInV4: sync(() => p.parseRegistry({ ...v4, services: { probe: { ...host, v: 2 } } })),
}
out.protocol = {
  request: sync(() => p.parseManagementRequest({ v: 2, method: 'addHostService', defaultOn: true, name: 'probe' })),
  requestExtra: sync(() => p.parseManagementRequest({ v: 2, method: 'addHostService', defaultOn: true, name: 'probe', url: 'http://h' })),
  reply: sync(() => p.parseManagementReply({ v: 2, ok: true, value: { services: [{ ...host, v: 6, defaultOn: true, instructions: null, sectionDefaults: {} }, { ...readOnce.ok.services.reader, headers: [{ name: 'Authorization', set: false }] }], offers: [{ name: 'other', description: 'd' }] } })),
  emptyReply: sync(() => p.parseManagementReply({ v: 2, ok: true, value: { services: [], offers: [] } })),
  hostListingWithHeaders: sync(() => p.parseManagementReply({ v: 2, ok: true, value: { services: [{ ...host, v: 6, defaultOn: true, instructions: null, sectionDefaults: {}, headers: [] }], offers: [] } })),
  offerExtra: sync(() => p.parseManagementReply({ v: 2, ok: true, value: { services: [], offers: [{ name: 'x', description: 'd', functions: [] }] } })),
}

// R3: addHostService, listServices and removeService on a real manager.
let stored = null
const storage = { async open(spec) { return { global: { get: () => stored ?? spec.global.initial, set: async (value) => { stored = JSON.parse(JSON.stringify(value)) } }, close: async () => {} } } }
const deleted = []
const credentials = { async readRecord() { return undefined }, async modifyRecord(key, mutate) { return mutate(undefined) }, async deleteRecord(key) { deleted.push(key) } }
const dshHome = mkdtempSync(join(tmpdir(), 'hs-ac4-home-'))
const socketRoot = realpathSync(mkdtempSync(join(tmpdir(), 'hs-ac4-root-')))
const manager = new RuntimeManager(await RegistryStore.open(storage), { async confine() { throw new Error('no scan in this test') } }, credentials, {
  python: 'unused', scriptPath: '/unused/server.py', identityScriptPath: 'unused', dshHome, socketRoot,
})
let poked = 0
// R11 (runtime-quick-bind R7): an offer change reaches the panel on the runtime stream.
manager.subscribeRuntimes(() => { poked += 1 })
const disposeHost = manager.offers.offer(offer('probe'))
manager.offers.offer(offer('reader'))
out.pokedByOffers = poked
out.manager = {
  before: await manager.listServices(),
  notOffered: await attempt(() => manager.addHostService('ghost', true)),
  url: await attempt(() => manager.addService('reader', 'http://127.0.0.1:1/mcp', [], true)),
  sameNameAsUrl: await attempt(() => manager.addHostService('reader', true)),
  added: await attempt(() => manager.addHostService('probe', true)),
  addedTwice: await attempt(() => manager.addHostService('probe', true)),
  urlOverHost: await attempt(() => manager.addService('probe', 'http://127.0.0.1:2/mcp', [], true)),
}
out.storedHost = stored.services.probe
out.storedVersion = stored.v
out.listed = await manager.listServices()
out.removed = await attempt(() => manager.removeService('probe'))
out.deletedCredentials = deleted
out.offerSurvivesRemove = manager.offers.get('probe') !== undefined
disposeHost()
out.afterDispose = await manager.listServices()
// Review P2: names that are Object.prototype properties are ordinary names everywhere.
manager.offers.offer(offer('valueOf'))
out.inherited = {
  offered: (await manager.listServices()).offers.map(item => item.name),
  addHost: await attempt(() => manager.addHostService('valueOf', true)),
  addUrl: await attempt(() => manager.addService('toString', 'http://127.0.0.1:3/mcp', [], true)),
  removeUnregistered: await attempt(() => manager.removeService('constructor')),
}
out.inherited.listed = (await manager.listServices()).services.map(item => [item.name, item.kind])
manager.dispose()
for (const dir of [dshHome, socketRoot]) rmSync(dir, { recursive: true, force: true })
console.log(JSON.stringify(out))
"""


@unittest.skipUnless(
    (DIST / "host-services.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class HostServicesRulesUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        done = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                DIST.as_uri(),
                RUNTIME,
                A,
                R1,
                R2,
            ],  # fmt: skip
            capture_output=True,
            text=True,
            timeout=60,
        )
        if done.returncode != 0:
            raise AssertionError(done.stderr)
        cls.r = json.loads(done.stdout)

    def test_r1_a_second_offer_of_a_name_is_refused(self):
        self.assertEqual(
            self.r["offerRules"]["again"]["error"],
            'host service "probe" is already provided by another plugin',
        )

    def test_r1_names_follow_the_url_service_name_rule(self):
        errors = [item["error"] for item in self.r["offerRules"]["badNames"]]
        for error in errors:
            self.assertTrue(error.startswith("host service name is not usable: "), error)  # fmt: skip
        self.assertIn("starts with a lowercase letter", errors[0])
        self.assertIn("Python keyword", errors[3])
        self.assertIn("svc.help", errors[4])

    def test_r1_an_exactly_repeated_function_name_is_refused(self):
        self.assertEqual(
            self.r["offerRules"]["duplicate"]["error"],
            'host service "dup" lists function "send" twice',
        )

    def test_r1_names_that_meet_in_python_are_left_to_the_scan(self):
        self.assertEqual(self.r["offerRules"]["nearDuplicate"], {"ok": True})

    def test_r1_dispose_removes_only_its_own_offer(self):
        self.assertEqual(
            self.r["offersListed"],
            [
                {"name": "probe", "description": "the probe service"},
                {"name": "near", "description": "the near service"},
            ],  # fmt: skip
        )
        self.assertEqual(self.r["offersAfterDispose"], {"get": True, "list": ["near"]})
        self.assertTrue(self.r["secondSurvivesOldDispose"])
        # probe, near, dispose, probe again, dispose: one change each; a repeated dispose is none.
        self.assertEqual(self.r["changes"], 5)

    def test_review_p3_the_name_is_fixed_at_registration(self):
        renamed = self.r["renamed"]
        self.assertEqual(renamed["list"], ["chat"])
        self.assertEqual(renamed["getChat"], "chat")
        self.assertTrue(renamed["getTeam"])
        self.assertEqual(renamed["afterDispose"], {"getChat": True, "list": []})

    def test_review_p2_object_prototype_names_are_ordinary_names(self):
        inherited = self.r["inherited"]
        self.assertEqual(inherited["offered"], ["valueOf"])
        self.assertIn("ok", inherited["addHost"])
        self.assertIn("ok", inherited["addUrl"])
        self.assertIn("ok", inherited["removeUnregistered"])
        self.assertEqual(
            sorted(inherited["listed"]),
            [["reader", "url"], ["toString", "url"], ["valueOf", "host"]],
        )

    def test_r10_a_v4_registry_is_read_as_v5_and_stays_readable(self):
        registry = self.r["v4"]["ok"]
        self.assertEqual(registry["v"], 9)  # service-instructions-prompt R14
        reader = registry["services"]["reader"]
        self.assertEqual(
            (
                reader["v"],
                reader["kind"],
                reader["url"],
                reader["headers"],
                reader["registrationId"],
            ),  # fmt: skip
            (6, "url", "http://h/mcp", [{"name": "Authorization"}], R1),
        )
        self.assertEqual(
            registry["runtimes"][RUNTIME]["services"],
            {"reader": {"registrationId": R1, "digest": A}},
        )
        self.assertEqual(registry["bindings"]["s1"]["runtimeId"], RUNTIME)
        self.assertEqual(self.r["v4Reread"]["ok"], registry)

    def test_r10_kind_checks(self):
        kinds = self.r["kinds"]
        self.assertEqual(kinds["host"]["ok"]["services"]["probe"]["kind"], "host")
        self.assertEqual(
            kinds["unknownKind"]["error"], "service record kind is unknown"
        )
        self.assertEqual(kinds["noKind"]["error"], "service record kind is unknown")
        self.assertIn('unknown field "url"', kinds["hostWithUrl"]["error"])
        self.assertIn('unknown field "headers"', kinds["hostWithHeaders"]["error"])
        self.assertIn("not registrable", kinds["hostBadName"]["error"])
        self.assertIn("error", kinds["hostInV4"])

    def test_r3_the_management_protocol(self):
        protocol = self.r["protocol"]
        self.assertEqual(protocol["request"]["ok"], {"v": 2, "method": "addHostService", "name": "probe", "defaultOn": True})  # fmt: skip
        self.assertIn("error", protocol["requestExtra"])
        value = protocol["reply"]["ok"]["value"]
        self.assertEqual([service["kind"] for service in value["services"]], ["host", "url"])  # fmt: skip
        self.assertEqual(value["offers"], [{"name": "other", "description": "d"}])
        self.assertEqual(protocol["emptyReply"]["ok"]["value"], {"services": [], "offers": []})  # fmt: skip
        self.assertIn("error", protocol["hostListingWithHeaders"])
        self.assertIn("error", protocol["offerExtra"])

    def test_r11_offer_changes_reach_the_panel(self):
        self.assertEqual(self.r["pokedByOffers"], 2)

    def test_r2_offers_lists_only_names_not_registered(self):
        self.assertEqual(self.r["manager"]["before"]["services"], [])
        self.assertEqual(
            [offer["name"] for offer in self.r["manager"]["before"]["offers"]],
            ["probe", "reader"],  # fmt: skip
        )
        # reader is a URL service now and probe a host service: neither is addable.
        self.assertEqual(self.r["listed"]["offers"], [])

    def test_r3_add_host_service(self):
        manager = self.r["manager"]
        self.assertEqual(
            (manager["notOffered"]["code"], manager["notOffered"]["error"]),
            ("BAD_REQUEST", 'no plugin provides a host service named "ghost"'),
        )
        self.assertEqual(manager["sameNameAsUrl"]["error"], 'a service named "reader" is already registered')  # fmt: skip
        self.assertEqual(manager["addedTwice"]["error"], 'a service named "probe" is already registered')  # fmt: skip
        self.assertEqual(manager["urlOverHost"]["error"], 'a service named "probe" is already registered')  # fmt: skip
        stored = self.r["storedHost"]
        self.assertEqual(
            sorted(stored), ["addedAt", "defaultOn", "instructions", "kind", "name", "registrationId", "scan", "sectionDefaults", "v"]
        )
        self.assertEqual((stored["v"], stored["kind"], self.r["storedVersion"]), (6, "host", 9))  # fmt: skip
        # Scanned once, as addService does (the scan fails in this test: no runtime Python).
        self.assertFalse(stored["scan"]["ok"])
        added = next(item for item in manager["added"]["ok"]["services"] if item["name"] == "probe")  # fmt: skip
        self.assertEqual(added["kind"], "host")
        self.assertNotIn("url", added)
        self.assertNotIn("headers", added)

    def test_r4_remove_drops_the_registration_not_the_offer(self):
        removed = self.r["removed"]["ok"]
        self.assertEqual([item["name"] for item in removed["services"]], ["reader"])
        self.assertEqual([offer["name"] for offer in removed["offers"]], ["probe"])
        self.assertEqual(self.r["deletedCredentials"], [])
        self.assertTrue(self.r["offerSurvivesRemove"])
        self.assertEqual(self.r["afterDispose"]["offers"], [])


if __name__ == "__main__":
    unittest.main()
