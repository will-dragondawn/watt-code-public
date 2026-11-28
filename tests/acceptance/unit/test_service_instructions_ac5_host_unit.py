"""service-instructions AC-2/AC-4/AC-5 unit (R4, R5, R6, R9): a host offer's sections in tools/list, the v7 -> v8 registry, and what a scan result does to the stored instructions."""

import json
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
KEY = "com.dragon-dawn-workshop/instructions"
A = "a" * 64

SCRIPT = r"""
const [dist, A] = process.argv.slice(1)
const p = await import(`${dist}/runtime-protocol.js`)
const h = await import(`${dist}/host-services.js`)
const { RuntimeManager } = await import(`${dist}/runtime-manager.js`)
const { RegistryStore } = await import(`${dist}/runtime-registry.js`)
const { chmodSync, mkdtempSync, realpathSync, rmSync, writeFileSync } = await import('node:fs')
const { tmpdir } = await import('node:os')
const { join } = await import('node:path')

const sync = fn => { try { return { ok: fn() } } catch (error) { return { error: error.message } } }
const out = {}

// R6: answerHost.
const fn = name => ({ name, description: `does ${name}`, inputSchema: { type: 'object' }, outputSchema: { type: 'object' }, handler: async () => ({}) })
const list = offer => h.answerHost(offer, { jsonrpc: '2.0', id: 1, method: 'tools/list', params: {} }, { sessionId: null })
const plain = { name: 'probe', description: 'a probe', functions: [fn('echo')] }
const sections = [{ id: 'rules', title: 'Probe rules', text: '- one\n- two' }]
// Not checked at registration or here: the scan judges it.
const junk = [{ id: 'Bad', extra: 1 }, 'text']
out.key = h.INSTRUCTIONS_KEY
out.answers = {
  plain: JSON.stringify(await list(plain)),
  withSections: await list({ ...plain, sections }),
  empty: await list({ ...plain, sections: [] }),
  junk: await list({ ...plain, sections: junk }),
}
const offers = new h.HostOffers()
out.offerWithJunk = sync(() => { offers.offer({ ...plain, sections: junk }); return true })

// R9: the registry.
const at = '2026-01-01T00:00:00.000Z'
const R1 = 'sr1_11111111-1111-4111-8111-111111111111'
const R2 = 'sr1_22222222-2222-4222-8222-222222222222'
const scan = { at, ok: true, digest: A, functions: 1, title: null, version: null }
const url4 = { v: 4, defaultOn: false, kind: 'url', name: 'reader', registrationId: R1, url: 'http://h/mcp', headers: [{ name: 'Authorization' }], addedAt: at, scan }
const host4 = { v: 4, defaultOn: true, kind: 'host', name: 'hall', registrationId: R2, addedAt: at, scan: null }
const v7 = { v: 7, runtimes: {}, bindings: {}, services: { reader: url4, hall: host4 }, sessionServices: { 'ses-1': { [R1]: true, [R2]: false } } }
const read = p.parseRegistry(v7)
const good = { sections: [{ id: 'rules', title: 'Rules', text: 'text' }, { id: 'more', title: 'More', text: 'x' }] }
const v8 = (instructions, base = read.services.reader) => ({ ...JSON.parse(JSON.stringify(read)), services: { reader: { ...base, instructions }, hall: read.services.hall } })
const reader8 = fields => { const record = { ...read.services.reader, ...fields }; return { ...JSON.parse(JSON.stringify(read)), services: { reader: record, hall: read.services.hall } } }
const without = (record, key) => { const copy = { ...record }; delete copy[key]; return copy }
out.registry = {
  fromV7: read,
  again: sync(() => p.parseRegistry(JSON.parse(JSON.stringify(read)))),
  empty: p.emptyRegistry().v,
  accepted: {
    sections: sync(() => p.parseRegistry(v8(good)).services.reader.instructions),
    noSections: sync(() => p.parseRegistry(v8({ sections: [] })).services.reader.instructions),
    error: sync(() => p.parseRegistry(v8({ error: 'instructions: not an object' })).services.reader.instructions),
    onHost: sync(() => p.parseRegistry({ ...v8(null), services: { reader: read.services.reader, hall: { ...read.services.hall, instructions: good } } }).services.hall.instructions),
  },
  refused: {
    v10: sync(() => p.parseRegistry({ ...read, v: 10 })),
    v7WithInstructions: sync(() => p.parseRegistry({ ...v7, services: { reader: { ...url4, instructions: null }, hall: host4 } })),
    v8WithV4Record: sync(() => p.parseRegistry({ ...v7, v: 8 })),
    v7WithV5Record: sync(() => p.parseRegistry({ ...read, v: 7 })),
    v8WithoutSessionServices: sync(() => p.parseRegistry(without(JSON.parse(JSON.stringify(read)), 'sessionServices'))),
    missing: sync(() => p.parseRegistry(reader8({ instructions: undefined }))),
    missingKey: sync(() => p.parseRegistry({ ...JSON.parse(JSON.stringify(read)), services: { reader: without(read.services.reader, 'instructions'), hall: read.services.hall } })),
    missingOnHost: sync(() => p.parseRegistry({ ...JSON.parse(JSON.stringify(read)), services: { reader: read.services.reader, hall: without(read.services.hall, 'instructions') } })),
    text: sync(() => p.parseRegistry(v8('rules'))),
    list: sync(() => p.parseRegistry(v8([]))),
    emptyObject: sync(() => p.parseRegistry(v8({}))),
    both: sync(() => p.parseRegistry(v8({ sections: [], error: 'x' }))),
    extraKey: sync(() => p.parseRegistry(v8({ sections: [], v: 1 }))),
    errorNotString: sync(() => p.parseRegistry(v8({ error: 3 }))),
    sectionsNotList: sync(() => p.parseRegistry(v8({ sections: {} }))),
    sectionNotObject: sync(() => p.parseRegistry(v8({ sections: ['x'] }))),
    sectionExtraKey: sync(() => p.parseRegistry(v8({ sections: [{ id: 'a', title: 't', text: 'x', order: 1 }] }))),
    sectionMissingKey: sync(() => p.parseRegistry(v8({ sections: [{ id: 'a', title: 't' }] }))),
    idNotString: sync(() => p.parseRegistry(v8({ sections: [{ id: 1, title: 't', text: 'x' }] }))),
    titleNotString: sync(() => p.parseRegistry(v8({ sections: [{ id: 'a', title: null, text: 'x' }] }))),
    textNotString: sync(() => p.parseRegistry(v8({ sections: [{ id: 'a', title: 't', text: ['x'] }] }))),
  },
}

// R4, R5: the manager and a scan process that prints whatever line the test put in a file.
let stored = null
const storage = { async open(spec) { return { global: { get: () => stored ?? spec.global.initial, set: async (value) => { stored = JSON.parse(JSON.stringify(value)) } }, close: async () => {} } } }
const credentials = { async readRecord() { return undefined }, async modifyRecord(key, mutate) { return mutate(undefined) }, async deleteRecord() {} }
const dshHome = mkdtempSync(join(tmpdir(), 'si-home-'))
const socketRoot = realpathSync(mkdtempSync(join(tmpdir(), 'si-root-')))
const linePath = join(dshHome, 'line.json')
const python = join(dshHome, 'scan.sh')
writeFileSync(python, `#!/bin/sh\ncat '${linePath}'\n`)
chmodSync(python, 0o755)
const manager = new RuntimeManager(await RegistryStore.open(storage), { async confine(argv) { return { enforcement: 'full', argv } } }, credentials, {
  python, scriptPath: '/unused/server.py', identityScriptPath: 'unused', dshHome, socketRoot,
})
let poked = 0
manager.subscribeRuntimes(() => { poked += 1 })
const okLine = instructions => ({ ok: true, digest: A, functions: 1, title: null, version: null, ...(instructions === undefined ? {} : { instructions }) })
const step = async (line, first = false) => {
  writeFileSync(linePath, typeof line === 'string' ? line : JSON.stringify(line))
  const before = poked
  const reply = first ? await manager.addService('reader', 'http://127.0.0.1:1/mcp', [], true) : await manager.scanServices()
  const record = stored.services.reader
  return { instructions: record.instructions, listed: reply.services[0].instructions, scan: { ok: record.scan.ok, digest: record.scan.digest, error: record.scan.error ?? null, keys: Object.keys(record.scan).sort() }, poked: poked - before }
}
const one = { sections: [{ id: 'rules', title: 'Rules', text: 'first text' }] }
const two = { sections: [{ id: 'rules', title: 'Rules', text: 'second text' }] }
out.manager = {}
// The first scan cannot read the service: the record still has what it was registered with.
out.manager.unreadFirst = await step({ ok: false, error: 'cannot read the service: connection refused', digest: null }, true)
out.manager.first = await step(okLine(one))
out.manager.same = await step(okLine(one))
out.manager.changed = await step(okLine(two))
out.manager.unread = await step({ ok: false, error: 'cannot read the service: connection refused', digest: null })
out.manager.unusableList = await step({ ok: false, error: 'type "Answer" is defined differently', digest: '0'.repeat(64), instructions: { error: 'instructions: unsupported version 2' } })
out.manager.malformed = await step(okLine({ sections: [{ id: 'rules', title: 'Rules', text: 'x', extra: 1 }] }))
out.manager.none = await step(okLine(null))
out.manager.noLine = await step('')
// A result line over execFile's default 1 MiB output cap.
const large = await step(okLine({ sections: [{ id: 'rules', title: 'Rules', text: 'x'.repeat(2 * 1024 * 1024) }] }))
out.manager.large = { ok: large.scan.ok, length: large.instructions.sections[0].text.length }
out.manager.back = await step(okLine(one))
// The panel's reply parses with the text in it.
const listing = await manager.listServices()
out.reply = sync(() => p.parseManagementReply({ v: 2, ok: true, value: listing }).value.services[0].instructions)
// A default order held by a section the service no longer hands out gives the number up; a current one keeps it.
await step(okLine({ sections: [{ id: 'rules', title: 'Rules', text: 'x' }, { id: 'more', title: 'More', text: 'y' }] }))
await manager.setSectionDefault('reader', 'old', 850, false)
await manager.setSectionDefault('reader', 'rules', 850, true)
const taken = await manager.setSectionDefault('reader', 'more', 850, true).then(() => null, error => error.message)
out.defaults = { taken, stored: stored.services.reader.sectionDefaults }
manager.dispose()
rmSync(dshHome, { recursive: true, force: true })
rmSync(socketRoot, { recursive: true, force: true })
process.stdout.write(JSON.stringify(out))
"""


def run() -> dict:
    done = subprocess.run(
        ["node", "--input-type=module", "-e", SCRIPT, DIST.as_uri(), A],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if done.returncode != 0:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


class HostOffer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run()

    def test_an_offer_without_sections_answers_exactly_as_before(self):
        # The whole answer as text, key order included: what host-services shipped.
        self.assertEqual(
            self.r["answers"]["plain"],
            '{"jsonrpc":"2.0","id":1,"result":{"tools":[{"name":"echo","description":"does echo","inputSchema":{"type":"object"},"outputSchema":{"type":"object"}}],'
            '"_meta":{"io.modelcontextprotocol/serverInfo":{"name":"probe","description":"a probe"}}}}',
        )

    def test_an_offer_with_sections_puts_them_under_the_key(self):
        self.assertEqual(self.r["key"], KEY)
        meta = self.r["answers"]["withSections"]["result"]["_meta"]
        self.assertEqual(list(meta), ["io.modelcontextprotocol/serverInfo", KEY])
        self.assertEqual(
            meta[KEY],
            {"v": 1, "sections": [{"id": "rules", "title": "Probe rules", "text": "- one\n- two"}]},
        )  # fmt: skip
        self.assertEqual(
            self.r["answers"]["empty"]["result"]["_meta"][KEY], {"v": 1, "sections": []}
        )

    def test_sections_are_not_checked_by_the_host(self):
        self.assertEqual(self.r["offerWithJunk"], {"ok": True})
        self.assertEqual(
            self.r["answers"]["junk"]["result"]["_meta"][KEY],
            {"v": 1, "sections": [{"id": "Bad", "extra": 1}, "text"]},
        )


class RegistryV8(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run()["registry"]

    def test_a_v7_registry_is_read_as_v8_with_no_instructions(self):
        registry = self.r["fromV7"]
        self.assertEqual((registry["v"], self.r["empty"]), (9, 9))
        reader, hall = registry["services"]["reader"], registry["services"]["hall"]
        self.assertEqual((reader["v"], reader["instructions"]), (6, None))
        self.assertEqual((hall["v"], hall["instructions"]), (6, None))
        self.assertEqual(
            (reader["defaultOn"], reader["url"], reader["headers"], reader["scan"]["digest"]),
            (False, "http://h/mcp", [{"name": "Authorization"}], A),
        )  # fmt: skip
        self.assertEqual(
            registry["sessionServices"],
            {
                "ses-1": {
                    "sr1_11111111-1111-4111-8111-111111111111": True,
                    "sr1_22222222-2222-4222-8222-222222222222": False,
                }
            },
        )

    def test_what_was_read_is_written_and_read_again(self):
        self.assertEqual(self.r["again"]["ok"], self.r["fromV7"])

    def test_the_three_shapes_are_stored(self):
        accepted = self.r["accepted"]
        good = {
            "sections": [
                {"id": "rules", "title": "Rules", "text": "text"},
                {"id": "more", "title": "More", "text": "x"},
            ]
        }
        self.assertEqual(accepted["sections"]["ok"], good)
        self.assertEqual(accepted["noSections"]["ok"], {"sections": []})
        self.assertEqual(accepted["error"]["ok"], {"error": "instructions: not an object"})  # fmt: skip
        self.assertEqual(accepted["onHost"]["ok"], good)

    def test_everything_else_refuses_the_open(self):
        for name, result in self.r["refused"].items():
            with self.subTest(name=name):
                self.assertIn("error", result)
                self.assertNotIn("ok", result)


class ScanResults(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.all = run()
        cls.r = cls.all["manager"]

    ONE = {"sections": [{"id": "rules", "title": "Rules", "text": "first text"}]}
    TWO = {"sections": [{"id": "rules", "title": "Rules", "text": "second text"}]}

    def test_a_new_service_has_none_before_a_scan_reads_it(self):
        step = self.r["unreadFirst"]
        self.assertIsNone(step["instructions"])
        self.assertFalse(step["scan"]["ok"])

    def test_a_scan_that_read_the_list_stores_what_it_handed_out(self):
        step = self.r["first"]
        self.assertEqual(step["instructions"], self.ONE)
        self.assertEqual(step["listed"], self.ONE)
        self.assertEqual(step["poked"], 1)
        # The scan state keeps its own keys only.
        self.assertEqual(step["scan"]["keys"], ["at", "digest", "functions", "ok", "title", "version"])  # fmt: skip

    def test_an_unchanged_result_does_not_poke_the_panel(self):
        self.assertEqual(self.r["same"]["poked"], 0)

    def test_changed_text_alone_pokes_the_panel_and_keeps_the_digest(self):
        step = self.r["changed"]
        self.assertEqual(step["instructions"], self.TWO)
        self.assertEqual((step["scan"]["ok"], step["scan"]["digest"]), (True, A))
        self.assertEqual(step["poked"], 1)

    def test_an_unread_service_keeps_the_last_instructions(self):
        step = self.r["unread"]
        self.assertEqual(step["scan"]["error"], "cannot read the service: connection refused")  # fmt: skip
        self.assertEqual(step["instructions"], self.TWO)
        self.assertEqual(step["listed"], self.TWO)

    def test_a_list_that_cannot_become_a_catalog_still_updates_them(self):
        step = self.r["unusableList"]
        self.assertEqual(
            (step["scan"]["ok"], step["scan"]["digest"]), (False, "0" * 64)
        )
        self.assertEqual(step["instructions"], {"error": "instructions: unsupported version 2"})  # fmt: skip
        self.assertEqual(step["scan"]["keys"], ["at", "digest", "error", "ok"])

    def test_a_line_with_malformed_instructions_is_no_result(self):
        for name in ("malformed", "noLine"):
            with self.subTest(name=name):
                self.assertEqual(self.r[name]["scan"]["error"], "the scan process gave no result")  # fmt: skip
        # Nothing was read, so the previous value stays.
        self.assertEqual(self.r["malformed"]["instructions"], {"error": "instructions: unsupported version 2"})  # fmt: skip
        self.assertIsNone(self.r["noLine"]["instructions"])

    def test_a_result_over_one_mebibyte_is_still_read(self):
        self.assertEqual(self.r["large"], {"ok": True, "length": 2 * 1024 * 1024})

    def test_a_service_that_stops_handing_them_out_has_none(self):
        self.assertIsNone(self.r["none"]["instructions"])
        self.assertEqual(self.r["none"]["poked"], 1)
        self.assertEqual(self.r["back"]["instructions"], self.ONE)

    def test_a_vanished_sections_default_order_can_be_taken(self):
        defaults = self.all["defaults"]
        self.assertEqual(
            defaults["stored"],
            {
                "old": {"order": None, "include": False},
                "rules": {"order": 850, "include": True},
            },
        )
        self.assertIn("850", defaults["taken"])
        self.assertIn("reader", defaults["taken"])

    def test_the_listing_reply_parses_with_the_text(self):
        self.assertEqual(self.all["reply"]["ok"], self.ONE)


if __name__ == "__main__":
    unittest.main()
