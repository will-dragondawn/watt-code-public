"""service-instructions-prompt AC-5 unit (R5, R14): what is stored, and that anything else is refused.

The built protocol modules run under Node:
- a v8 registry with services is read as v9 with empty `sectionDefaults`, and
  what was read is written and read again;
- `sectionDefaults` and the registry version are strict;
- the apply record is v2 with an order on every slot, a v1 record is not read;
- the service sections record and the four new management requests are strict.
"""

import json
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"

SCRIPT = r"""
import { pathToFileURL } from 'node:url'
const load = name => import(pathToFileURL(`${process.argv[1]}/${name}`).href)
const p = await load('runtime-protocol.js')
const slots = await load('prompt-slots-protocol.js')
const sync = (call) => { try { return { ok: call() } } catch (error) { return { error: error.message } } }
const at = '2026-01-01T00:00:00.000Z'
const R1 = 'sr1_11111111-1111-4111-8111-111111111111'
const R2 = 'sr1_22222222-2222-4222-8222-222222222222'
const rules = { sections: [{ id: 'rules', title: 'Rules', text: 'text' }] }
const url5 = { v: 5, defaultOn: false, kind: 'url', name: 'reader', registrationId: R1, url: 'http://h/mcp', headers: [{ name: 'Authorization' }], addedAt: at, scan: null, instructions: rules }
const host5 = { v: 5, defaultOn: true, kind: 'host', name: 'hall', registrationId: R2, addedAt: at, scan: null, instructions: null }
const v8 = { v: 8, runtimes: {}, bindings: {}, services: { reader: url5, hall: host5 }, sessionServices: { 'ses-1': { [R1]: true } } }
const read = p.parseRegistry(v8)
const clone = value => JSON.parse(JSON.stringify(value))
const withDefaults = sectionDefaults => { const copy = clone(read); copy.services.reader.sectionDefaults = sectionDefaults; return copy }
const out = {}
out.registry = {
  fromV8: read,
  again: sync(() => p.parseRegistry(clone(read))),
  empty: p.emptyRegistry().v,
  accepted: sync(() => p.parseRegistry(withDefaults({ rules: { order: 850, include: true }, 'no-longer-offered': { order: null, include: false }, zero: { order: 0, include: true }, top: { order: 9999, include: true } })).services.reader.sectionDefaults),
  refused: {
    v10: sync(() => p.parseRegistry({ ...clone(read), v: 10 })),
    v8WithV6Record: sync(() => p.parseRegistry({ ...clone(read), v: 8 })),
    v9WithV5Record: sync(() => p.parseRegistry({ ...v8, v: 9 })),
    v8WithSectionDefaults: sync(() => p.parseRegistry({ ...v8, services: { reader: { ...url5, sectionDefaults: {} }, hall: host5 } })),
    missing: sync(() => p.parseRegistry(withDefaults(undefined))),
    notObject: sync(() => p.parseRegistry(withDefaults([]))),
    keyNotAnId: sync(() => p.parseRegistry(withDefaults({ Rules: { order: 1, include: true } }))),
    keyTooLong: sync(() => p.parseRegistry(withDefaults({ ['a'.repeat(65)]: { order: 1, include: true } }))),
    orderTooHigh: sync(() => p.parseRegistry(withDefaults({ rules: { order: 10000, include: true } }))),
    orderNegative: sync(() => p.parseRegistry(withDefaults({ rules: { order: -1, include: true } }))),
    orderFraction: sync(() => p.parseRegistry(withDefaults({ rules: { order: 1.5, include: true } }))),
    orderString: sync(() => p.parseRegistry(withDefaults({ rules: { order: '850', include: true } }))),
    orderMissing: sync(() => p.parseRegistry(withDefaults({ rules: { include: true } }))),
    includeNotBoolean: sync(() => p.parseRegistry(withDefaults({ rules: { order: 1, include: 'yes' } }))),
    extraKey: sync(() => p.parseRegistry(withDefaults({ rules: { order: 1, include: true, title: 'x' } }))),
  },
  listing: sync(() => p.parseManagementReply({ v: 2, ok: true, value: { services: [{ ...read.services.reader, sectionDefaults: { rules: { order: 850, include: true } }, headers: [{ name: 'Authorization', set: true }] }], offers: [] } }).value.services[0].sectionDefaults),
}

// The apply record.
const file = { kind: 'file', path: 'a.md', sha256: 'a'.repeat(64), bytes: 3 }
out.slotsRecord = {
  v2: slots.parseSlotsRecord({ v: 2, slots: [{ kind: 'text', text: 'x', order: 100 }, { ...file, order: 200 }] }) ?? null,
  v1: slots.parseSlotsRecord({ v: 1, slots: [{ kind: 'text', text: 'x' }] }) ?? null,
  v1WithOrders: slots.parseSlotsRecord({ v: 1, slots: [{ kind: 'text', text: 'x', order: 100 }] }) ?? null,
  v2WithoutOrder: slots.parseSlotsRecord({ v: 2, slots: [{ kind: 'text', text: 'x' }] }) ?? null,
  v2BadOrder: slots.parseSlotsRecord({ v: 2, slots: [{ ...file, order: 10000 }] }) ?? null,
  v3: slots.parseSlotsRecord({ v: 3, slots: [] }) ?? null,
}

// The service sections record.
const section = { id: 'rules', title: 'Rules', text: 'text', order: 850, include: true }
const copy = { registrationId: R1, name: 'reader', sections: [section] }
const record = services => sync(() => p.parseServiceSectionsRecord({ v: 1, services }))
out.sections = {
  good: record([copy, { registrationId: R2, name: 'hall', sections: [] }]),
  refused: {
    v2: sync(() => p.parseServiceSectionsRecord({ v: 2, services: [] })),
    noVersion: sync(() => p.parseServiceSectionsRecord({ services: [] })),
    extraKey: sync(() => p.parseServiceSectionsRecord({ v: 1, services: [], more: 1 })),
    notList: record({}),
    badRegistration: record([{ ...copy, registrationId: 'sr1_x' }]),
    sameRegistrationTwice: record([copy, copy]),
    sameSectionTwice: record([{ ...copy, sections: [section, section] }]),
    noOrder: record([{ ...copy, sections: [{ id: 'rules', title: 'Rules', text: 'text', include: true }] }]),
    badOrder: record([{ ...copy, sections: [{ ...section, order: 10000 }] }]),
    badId: record([{ ...copy, sections: [{ ...section, id: 'Rules' }] }]),
    includeNotBoolean: record([{ ...copy, sections: [{ ...section, include: 1 }] }]),
    sectionExtraKey: record([{ ...copy, sections: [{ ...section, sha256: 'x' }] }]),
    copyExtraKey: record([{ ...copy, on: true }]),
  },
}

// Requests and the reply.
const request = body => sync(() => p.parseManagementRequest({ v: 2, ...body }))
out.requests = {
  get: request({ method: 'serviceSections.get', sessionId: 's' }),
  set: request({ method: 'serviceSections.set', sessionId: 's', registrationId: R1, sectionId: 'rules', order: 850, include: false }),
  update: request({ method: 'serviceSections.update', sessionId: 's', registrationId: R1 }),
  setDefault: request({ method: 'setSectionDefault', name: 'reader', sectionId: 'rules', order: 850, include: true }),
  clearDefault: request({ method: 'setSectionDefault', name: 'reader', sectionId: 'rules', order: null, include: true }),
  apply: request({ method: 'slots.apply', sessionId: 's', slots: [{ kind: 'text', text: 'x', order: 100 }, { kind: 'file', path: 'a.md', order: 200 }] }),
  refused: {
    setWithoutOrder: request({ method: 'serviceSections.set', sessionId: 's', registrationId: R1, sectionId: 'rules', include: false }),
    setBadSection: request({ method: 'serviceSections.set', sessionId: 's', registrationId: R1, sectionId: 'Rules', order: 1, include: false }),
    setBadRegistration: request({ method: 'serviceSections.set', sessionId: 's', registrationId: 'x', sectionId: 'rules', order: 1, include: false }),
    setExtra: request({ method: 'serviceSections.set', sessionId: 's', registrationId: R1, sectionId: 'rules', order: 1, include: false, title: 'x' }),
    updateWithoutRegistration: request({ method: 'serviceSections.update', sessionId: 's' }),
    getWithoutSession: request({ method: 'serviceSections.get' }),
    defaultOrderTooHigh: request({ method: 'setSectionDefault', name: 'reader', sectionId: 'rules', order: 10000, include: true }),
    defaultOrderString: request({ method: 'setSectionDefault', name: 'reader', sectionId: 'rules', order: '850', include: true }),
    defaultWithoutInclude: request({ method: 'setSectionDefault', name: 'reader', sectionId: 'rules', order: 850 }),
    applyExtraKey: request({ method: 'slots.apply', sessionId: 's', slots: [{ kind: 'text', text: 'x', order: 100, more: 1 }] }),
  },
}
// A row without an order is passed on for the apply to report, as plain JSON (no undefined values).
const bare = p.parseManagementRequest({ v: 2, method: 'slots.apply', sessionId: 's', slots: [{ kind: 'text', text: 'x' }, { kind: 'file', path: 'a.md', order: null }] })
out.requests.withoutOrder = { keys: bare.slots.map(slot => Object.keys(slot).sort()), sameAsJson: JSON.stringify(JSON.parse(JSON.stringify(bare))) === JSON.stringify(bare) && Object.values(bare.slots[0]).every(item => item !== undefined) }
const reply = value => sync(() => p.parseManagementReply({ v: 2, ok: true, value }).value)
out.reply = {
  good: reply({ copies: [copy], updatable: [R1, R2] }),
  refused: {
    extraKey: reply({ copies: [], updatable: [], services: [] }),
    missingUpdatable: reply({ copies: [] }),
    badUpdatable: reply({ copies: [], updatable: ['x'] }),
    badCopy: reply({ copies: [{ ...copy, sections: [{ ...section, order: null }] }], updatable: [] }),
  },
}
console.log(JSON.stringify(out))
"""


@unittest.skipUnless(
    (DIST / "prompt-sequence.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class ServiceInstructionsPromptAc5Storage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            ["node", "--input-type=module", "-e", SCRIPT, str(DIST)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.r = json.loads(completed.stdout)

    def test_a_v8_registry_is_read_as_v9_with_no_section_defaults(self):
        registry = self.r["registry"]
        read = registry["fromV8"]
        self.assertEqual((read["v"], registry["empty"]), (9, 9))
        reader, hall = read["services"]["reader"], read["services"]["hall"]
        self.assertEqual((reader["v"], reader["sectionDefaults"]), (6, {}))
        self.assertEqual((hall["v"], hall["sectionDefaults"]), (6, {}))
        self.assertEqual(
            reader["instructions"],
            {"sections": [{"id": "rules", "title": "Rules", "text": "text"}]},
        )
        self.assertEqual(
            read["sessionServices"],
            {"ses-1": {"sr1_11111111-1111-4111-8111-111111111111": True}},
        )
        self.assertEqual(registry["again"]["ok"], read)

    def test_section_defaults_are_stored_as_given(self):
        self.assertEqual(
            self.r["registry"]["accepted"]["ok"],
            {
                "rules": {"order": 850, "include": True},
                "no-longer-offered": {"order": None, "include": False},
                "zero": {"order": 0, "include": True},
                "top": {"order": 9999, "include": True},
            },
        )
        self.assertEqual(
            self.r["registry"]["listing"]["ok"],
            {"rules": {"order": 850, "include": True}},
        )

    def test_every_other_registry_refuses_the_open(self):
        refused = self.r["registry"]["refused"]
        self.assertEqual(len(refused), 15)
        for name, result in refused.items():
            self.assertIn("error", result, name)

    def test_the_apply_record_is_v2_and_v1_is_not_read(self):
        record = self.r["slotsRecord"]
        self.assertEqual(
            record["v2"],
            {
                "v": 2,
                "slots": [
                    {"kind": "text", "text": "x", "order": 100},
                    {
                        "kind": "file",
                        "path": "a.md",
                        "sha256": "a" * 64,
                        "bytes": 3,
                        "order": 200,
                    },
                ],
            },
        )
        for name in ("v1", "v1WithOrders", "v2WithoutOrder", "v2BadOrder", "v3"):
            self.assertIsNone(record[name], name)

    def test_the_service_sections_record_is_strict(self):
        sections = self.r["sections"]
        self.assertEqual(len(sections["good"]["ok"]["services"]), 2)
        self.assertEqual(
            sections["good"]["ok"]["services"][0]["sections"],
            [
                {
                    "id": "rules",
                    "title": "Rules",
                    "text": "text",
                    "order": 850,
                    "include": True,
                }
            ],
        )
        self.assertEqual(len(sections["refused"]), 13)
        for name, result in sections["refused"].items():
            self.assertIn("error", result, name)
        self.assertIn("unsupported version", sections["refused"]["v2"]["error"])

    def test_the_new_requests_and_reply_are_strict(self):
        requests = self.r["requests"]
        for name in ("get", "set", "update", "setDefault", "clearDefault", "apply"):
            self.assertIn("ok", requests[name], name)
        self.assertEqual(requests["set"]["ok"]["order"], 850)
        self.assertIsNone(requests["clearDefault"]["ok"]["order"])
        self.assertEqual(
            [slot["order"] for slot in requests["apply"]["ok"]["slots"]], [100, 200]
        )
        self.assertEqual(
            requests["withoutOrder"],
            {"keys": [["kind", "text"], ["kind", "order", "path"]], "sameAsJson": True},
        )
        self.assertEqual(len(requests["refused"]), 10)
        for name, result in requests["refused"].items():
            self.assertIn("error", result, name)
        reply = self.r["reply"]
        self.assertEqual(len(reply["good"]["ok"]["updatable"]), 2)
        for name, result in reply["refused"].items():
            self.assertIn("error", result, name)


if __name__ == "__main__":
    unittest.main()
