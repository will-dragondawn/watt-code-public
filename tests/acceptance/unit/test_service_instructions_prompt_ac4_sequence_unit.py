"""service-instructions-prompt AC-4 unit (R1, R2, R4, R7-R12, invariant 1): one sequence, refused instead of guessed.

The built modules run under Node against fake sessions whose logs are plain
event arrays:
- `checkSequence` returns each kind of problem with its fixed text, and counts
  the included sections of a service whether it is open or not;
- `composeSequence` sorts slots and the open services' included sections by order;
- `PromptSlots.apply` marks the row that has no order, a bad one, or one a
  service section already uses, and keeps what was applied;
- `ServiceSections`: a new session's copy, a change from the box, Update, and
  the refusals (a clash, 65537 bytes together with the slots: invariant 1).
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
const { PromptSlots } = await load('prompt-slots.js')
const { ServiceSections } = await load('service-sections.js')
const { PROMPT_SLOTS_EVENT } = await load('prompt-slots-protocol.js')
const { SERVICE_SECTIONS_EVENT } = await load('service-sections-protocol.js')
const q = await load('prompt-sequence.js')
const id = n => `sr1_${String(n).repeat(8)}-${String(n).repeat(4)}-4${String(n).repeat(3)}-8${String(n).repeat(3)}-${String(n).repeat(12)}`
const A = id(1), B = id(2), A2 = id(3)
const text = (order, value = 'x') => ({ kind: 'text', text: value, order })
const file = (order, bytes) => ({ kind: 'file', path: 'f.md', sha256: 'a'.repeat(64), bytes, order })
const section = (sid, order, include = true, body = sid) => ({ id: sid, title: sid.toUpperCase(), text: body, order, include })
const alpha = (sections = [section('a', 150)]) => ({ registrationId: A, name: 'alpha', sections })
const beta = (sections = [section('b1', 250), section('b2', 260)]) => ({ registrationId: B, name: 'beta', sections })
const out = {}

// checkSequence: every kind of problem, and its fixed text.
const check = (slots, services = []) => { const problem = q.checkSequence(slots, services); return problem === null ? null : { problem, text: q.sequenceMessage(problem) } }
out.check = {
  fine: check([text(100), file(200, 10), text(900)], [alpha(), beta()]),
  missing: check([text(100), { kind: 'text', text: 'x' }]),
  nullOrder: check([text(null)]),
  tooHigh: check([text(10000)]),
  negative: check([text(-1)]),
  fraction: check([text(1.5)]),
  string: check([text('150')]),
  twoSlots: check([text(100), text(200), text(200)]),
  slotAndSection: check([text(150)], [alpha()]),
  twoSections: check([], [alpha(), beta([section('b1', 150)])]),
  excludedDoesNotCount: check([text(150)], [alpha([section('a', 150, false)])]),
  exact: check([file(100, 32768)], [alpha([section('a', 150, true, 'y'.repeat(32768))])]),
  over: check([file(100, 32768)], [alpha([section('a', 150, true, 'y'.repeat(32768) + 'é')])]),
  excludedBytesDoNotCount: check([file(100, 65536)], [alpha([section('a', 150, false, 'y'.repeat(100))])]),
  orderBeforeSize: check([file(100, 65537), text(100)]),
}
out.messages = {
  missingOrder: q.SEQUENCE_MESSAGES.missingOrder('section 3'),
  badOrder: q.SEQUENCE_MESSAGES.badOrder('service beta/b1'),
  duplicate: q.SEQUENCE_MESSAGES.duplicate(150, 'section 1', 'service alpha/a'),
  tooLarge: q.SEQUENCE_MESSAGES.tooLarge(65537, 65536),
}

// composeSequence: sorted by order; only open services, only included sections.
const resolved = [text(900, 'last'), file(200, 4), text(100, 'first')].map(recorded => ({ recorded, content: recorded.kind === 'text' ? recorded.text : 'FILE' }))
const copies = [alpha(), beta([section('b1', 250), section('b2', 260, false)])]
const brief = parts => parts.map(part => `${String(part.order)} ${part.from} ${part.source} ${part.content}`)
out.compose = {
  alphaOnly: brief(q.composeSequence(resolved, copies, r => r === A)),
  both: brief(q.composeSequence(resolved, copies, () => true)),
  none: brief(q.composeSequence([], copies, () => false)),
  slotIndex: q.composeSequence(resolved, [], () => true).map(part => part.index),
}

// Fake sessions and the two host classes wired as the host wires them.
let n = 0
const session = (events = []) => ({ header: { id: `s${++n}`, cwd: '/nowhere' }, events, snapshotEvents() { return this.events } })
const system = (s, value) => s.events.push({ type: 'system/message', seq: s.events.length, data: { message: { role: 'system', content: [{ type: 'text', text: value }] } } })
const count = (s, type) => s.events.filter(event => event.type === type).length
function host(registry, open = () => true) {
  const sections = new ServiceSections((s, record) => { s.events.push({ type: SERVICE_SECTIONS_EVENT, seq: s.events.length, data: structuredClone(record) }) }, () => registry.services)
  const slots = new PromptSlots((s, record) => { s.events.push({ type: PROMPT_SLOTS_EVENT, seq: s.events.length, data: structuredClone(record) }) }, s => sections.copiesOf(s), (sessionId, registrationId) => open(registrationId))
  return { sections, slots }
}
const offered = (sid, body = sid) => ({ id: sid, title: sid.toUpperCase(), text: body })
const service = (name, registrationId, sections, sectionDefaults) => ({ v: 6, defaultOn: true, kind: 'host', name, registrationId, addedAt: '2026-01-01T00:00:00.000Z', scan: null, instructions: sections === null ? null : { sections }, sectionDefaults })
const attempt = (call) => { try { return { ok: call() } } catch (error) { return { error: error.message, code: error.code } } }

// R7: a new session's copy.
{
  const registry = { services: [
    service('alpha', A, [offered('a')], { a: { order: 150, include: true } }),
    service('beta', B, [offered('b1'), offered('b2'), offered('unset'), offered('nulled')], { b1: { order: 250, include: true }, b2: { order: 260, include: false }, nulled: { order: null, include: true }, gone: { order: 400, include: true } }),
    service('plain', id(4), null, {}),
    service('broken', id(5), null, {}),
  ] }
  registry.services[3].instructions = { error: 'instructions: not an object' }
  const h = host(registry)
  const fresh = session(); h.sections.copyForNewSession(fresh)
  const again = count(fresh, SERVICE_SECTIONS_EVENT); h.sections.copyForNewSession(fresh)
  const sent = session(); system(sent, 'FIXED'); h.sections.copyForNewSession(sent)
  const empty = session(); host({ services: [] }).sections.copyForNewSession(empty)
  out.copy = {
    record: fresh.events[0].data,
    records: [again, count(fresh, SERVICE_SECTIONS_EVENT)],
    sentRecords: count(sent, SERVICE_SECTIONS_EVENT),
    emptyRecord: empty.events[0]?.data ?? null,
    get: h.sections.get(fresh),
    firstStep: h.slots.slotsForStep(fresh),
    closedBeta: host(registry, r => r !== B).slots.slotsForStep(fresh),
  }
}

// R4, R9-R12: refusals, and that a refusal changes nothing.
{
  const big = 'y'.repeat(32768)
  const registry = { services: [
    service('alpha', A, [offered('a')], { a: { order: 150, include: true } }),
    service('beta', B, [offered('b1'), offered('b2', big)], { b1: { order: 250, include: true }, b2: { order: 260, include: false } }),
  ] }
  const closed = new Set([B])
  const h = host(registry, r => !closed.has(r))
  const s = session(); h.sections.copyForNewSession(s)
  const first = h.slots.apply(s, [text(100, 'one'), text(900, 'nine')])
  const before = h.slots.slotsForStep(s)
  const refused = {
    noOrder: h.slots.apply(s, [text(100), { kind: 'text', text: 'x' }]),
    badOrder: h.slots.apply(s, [text(100), text(10000)]),
    meetsService: h.slots.apply(s, [text(100), text(150)]),
    meetsClosedService: h.slots.apply(s, [text(250)]),
    twoRows: h.slots.apply(s, [text(100), text(300), text(300)]),
  }
  const afterApplies = { same: h.slots.slotsForStep(s) === before, slotRecords: count(s, PROMPT_SLOTS_EVENT) }
  const recorded = () => h.slots.recorded(s)
  const box = {
    toSlot: attempt(() => h.sections.set(s, recorded(), B, 'b1', 100, true)),
    toOpenService: attempt(() => h.sections.set(s, recorded(), B, 'b1', 150, true)),
    badOrder: attempt(() => h.sections.set(s, recorded(), B, 'b1', 10000, true)),
    noOrder: attempt(() => h.sections.set(s, recorded(), B, 'b1', null, true)),
    unknownSection: attempt(() => h.sections.set(s, recorded(), B, 'nope', 300, true)),
    unknownService: attempt(() => h.sections.set(s, recorded(), A2, 'a', 300, true)),
  }
  const sectionRecords = count(s, SERVICE_SECTIONS_EVENT)
  // Invariant 1: slots and service sections together may not pass 65536 bytes.
  const t = session(); h.sections.copyForNewSession(t)
  // alpha/a (1 byte) and beta/b1 (2) are included; with b2 (32768) this slot makes exactly 65536.
  h.slots.apply(t, [text(100, 'z'.repeat(32765))])
  const exactly = attempt(() => h.sections.set(t, h.slots.recorded(t), B, 'b2', 260, true).copies.length)
  h.sections.set(t, h.slots.recorded(t), B, 'b2', 260, false)
  h.slots.apply(t, [text(100, 'z'.repeat(32766))])
  const sentBefore = h.slots.slotsForStep(t)
  const recordsBefore = count(t, SERVICE_SECTIONS_EVENT)
  const over = attempt(() => h.sections.set(t, h.slots.recorded(t), B, 'b2', 260, true))
  out.refusals = {
    first: first.ok, refused, afterApplies, box, sectionRecords,
    total: { exactly, over, same: h.slots.slotsForStep(t) === sentBefore, records: [recordsBefore, count(t, SERVICE_SECTIONS_EVENT)] },
    slotsOverWithSections: (() => { const u = session(); h.sections.copyForNewSession(u); h.sections.set(u, [], B, 'b2', 260, true); return h.slots.apply(u, [text(100, 'z'.repeat(32765) + 'é')]) })(),
  }
  // A saved change is used by the next step, for this session only.
  const other = session(); h.sections.copyForNewSession(other)
  closed.clear()
  const moved = h.sections.set(s, recorded(), A, 'a', 950, true)
  h.sections.set(s, recorded(), B, 'b1', 250, false)
  out.change = { moved: moved.copies[0].sections[0], step: h.slots.slotsForStep(s), other: h.slots.slotsForStep(other), updatable: moved.updatable }
}

// R12: a preset's slots that clash with the copy fail alone; the sections go in.
{
  const registry = { services: [service('alpha', A, [offered('a')], { a: { order: 150, include: true } })] }
  const h = host(registry)
  const s = session(); h.sections.copyForNewSession(s)
  h.slots.autoApply(s, [text(100), text(150)])
  out.autoClash = { get: h.slots.get(s), step: h.slots.slotsForStep(s), slotRecords: count(s, PROMPT_SLOTS_EVENT) }
}

// R8, R11: Update, removal and a new registration.
{
  const registry = { services: [
    service('alpha', A, [offered('a')], { a: { order: 150, include: true } }),
    service('beta', B, [offered('b1'), offered('b2')], { b1: { order: 250, include: true }, b2: { order: 260, include: true } }),
  ] }
  const current = () => new Set(registry.services.map(item => item.registrationId))
  const h = host(registry, r => current().has(r))
  const s = session(); h.sections.copyForNewSession(s)
  h.sections.set(s, [], B, 'b1', 255, false)
  // beta changes b1, drops b2, adds b3 (default 270) and b4 (no default order).
  registry.services[1] = service('beta', B, [offered('b1', 'b1 new'), offered('b3'), offered('b4')], { b1: { order: 250, include: true }, b2: { order: 260, include: true }, b3: { order: 270, include: true } })
  const beforeUpdate = h.slots.slotsForStep(s)
  const updated = h.sections.update(s, [], B)
  const afterUpdate = h.slots.slotsForStep(s)
  // alpha is removed, then registered again under a new id.
  registry.services = registry.services.filter(item => item.name !== 'alpha')
  const removed = h.slots.slotsForStep(s)
  registry.services.push(service('alpha', A2, [offered('a', 'a again')], { a: { order: 150, include: true } }))
  const reRegistered = h.slots.slotsForStep(s)
  const stale = attempt(() => h.sections.update(s, [], A))
  const back = h.sections.update(s, [], A2)
  // A service with no usable instructions cannot be updated from.
  registry.services.push(service('plain', id(4), null, {}))
  out.update = {
    beforeUpdate, afterUpdate, removed, reRegistered, stale,
    beta: updated.copies.find(copy => copy.name === 'beta'),
    alphaCopies: back.copies.filter(copy => copy.name === 'alpha').map(copy => copy.registrationId === A2),
    afterBack: h.slots.slotsForStep(s),
    updatable: h.sections.get(s).updatable.length,
    plain: attempt(() => h.sections.update(s, [], id(4))),
    clash: (() => { registry.services[0] = service('beta', B, [offered('b1'), offered('b9')], { b9: { order: 150, include: true } }); return attempt(() => h.sections.update(s, [], B)) })(),
  }
}

// A new session whose default sections pass the limit together: brought under one section at a time.
{
  const big = 'x'.repeat(40 * 1024)
  const registry = { services: [1, 2, 3].map(i => service(`big${String(i)}`, id(5 + i), [offered('s', big)], { s: { order: 500 + i, include: true } })) }
  const h = host(registry)
  const s = session(); h.sections.copyForNewSession(s)
  const start = { step: h.slots.slotsForStep(s), get: h.slots.get(s) }
  const first = attempt(() => h.sections.set(s, [], id(6), 's', 501, false).copies.length)
  const stillOver = { step: h.slots.slotsForStep(s), get: h.slots.get(s) }
  const grow = attempt(() => h.sections.set(s, [], id(6), 's', 501, true))
  const sameSize = attempt(() => h.sections.set(s, [], id(7), 's', 600, true))
  const second = attempt(() => h.sections.set(s, [], id(7), 's', 502, false).copies.length)
  out.overAtCreation = { start, first, stillOver, grow, sameSize, second, get: h.slots.get(s).ok, bytes: Buffer.byteLength(h.slots.slotsForStep(s)) > 40 * 1024 }
}

// A removed service's copy is not sent but keeps its order until its section is taken out.
{
  const registry = { services: [service('alpha', A, [offered('a')], { a: { order: 850, include: true } })] }
  const h = host(registry, r => registry.services.some(item => item.registrationId === r))
  const s = session(); h.sections.copyForNewSession(s)
  registry.services = []
  const held = h.slots.apply(s, [text(850)])
  const listed = h.sections.get(s)
  h.sections.set(s, [], A, 'a', 850, false)
  out.removedCopy = { step: h.slots.slotsForStep(s) === '', held, listed: [listed.copies.length, listed.updatable.length], freed: h.slots.apply(s, [text(850)]).ok }
}

// A copy that cannot be read keeps sending what was sent last, and says why.
{
  const h = host({ services: [] })
  const s = session()
  system(s, 'FIXED\n===== additional section 1: service alpha/a =====\nA\n')
  s.events.push({ type: SERVICE_SECTIONS_EVENT, seq: s.events.length, data: { v: 2, services: [] } })
  out.unreadable = { step: h.slots.slotsForStep(s), get: h.slots.get(s), box: attempt(() => h.sections.get(s)) }
}
console.log(JSON.stringify(out))
"""

HEAD = "\n===== additional section {n}: {source} =====\n"


def part(n: int, source: str, content: str) -> str:
    return HEAD.format(n=n, source=source) + content + "\n"


@unittest.skipUnless(
    (DIST / "prompt-sequence.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class ServiceInstructionsPromptAc4Sequence(unittest.TestCase):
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

    def test_the_fixed_texts(self):
        self.assertEqual(
            self.r["messages"],
            {
                "missingOrder": "section 3 has no order",
                "badOrder": "service beta/b1: order must be an integer from 0 to 9999",
                "duplicate": "order 150 is used by both section 1 and service alpha/a",
                "tooLarge": "the sections have 65537 bytes; the limit is 65536",
            },
        )

    def test_check_sequence_names_each_problem(self):
        check = self.r["check"]
        for name in (
            "fine",
            "excludedDoesNotCount",
            "exact",
            "excludedBytesDoNotCount",
        ):
            self.assertIsNone(check[name], name)
        expected = {
            "missing": "section 2 has no order",
            "nullOrder": "section 1 has no order",
            "tooHigh": "section 1: order must be an integer from 0 to 9999",
            "negative": "section 1: order must be an integer from 0 to 9999",
            "fraction": "section 1: order must be an integer from 0 to 9999",
            "string": "section 1: order must be an integer from 0 to 9999",
            "twoSlots": "order 200 is used by both section 2 and section 3",
            "slotAndSection": "order 150 is used by both section 1 and service alpha/a",
            "twoSections": "order 150 is used by both service alpha/a and service beta/b1",
            "over": "the sections have 65538 bytes; the limit is 65536",
            "orderBeforeSize": "order 100 is used by both section 1 and section 2",
        }
        for name, text in expected.items():
            self.assertEqual(check[name]["text"], text, name)
        self.assertEqual(
            check["over"]["problem"],
            {"kind": "too-large", "total": 65538, "max": 65536},
        )
        self.assertEqual(
            check["tooHigh"]["problem"],
            {"kind": "bad-order", "where": "section 1", "order": 10000},
        )

    def test_compose_sorts_by_order_and_takes_open_included_sections(self):
        compose = self.r["compose"]
        self.assertEqual(
            compose["alphaOnly"],
            [
                "100 slot text first",
                "150 service service alpha/a a",
                "200 slot f.md FILE",
                "900 slot text last",
            ],
        )
        self.assertEqual(
            compose["both"],
            [
                "100 slot text first",
                "150 service service alpha/a a",
                "200 slot f.md FILE",
                "250 service service beta/b1 b1",
                "900 slot text last",
            ],
        )
        self.assertEqual(compose["none"], [])
        self.assertEqual(compose["slotIndex"], [2, 1, 0])

    def test_a_new_session_copies_the_sections_that_have_a_default_order(self):
        copy = self.r["copy"]
        self.assertEqual(
            copy["record"],
            {
                "v": 1,
                "services": [
                    {
                        "registrationId": "sr1_11111111-1111-4111-8111-111111111111",
                        "name": "alpha",
                        "sections": [
                            {
                                "id": "a",
                                "title": "A",
                                "text": "a",
                                "order": 150,
                                "include": True,
                            }
                        ],
                    },
                    {
                        "registrationId": "sr1_22222222-2222-4222-8222-222222222222",
                        "name": "beta",
                        "sections": [
                            {
                                "id": "b1",
                                "title": "B1",
                                "text": "b1",
                                "order": 250,
                                "include": True,
                            },
                            {
                                "id": "b2",
                                "title": "B2",
                                "text": "b2",
                                "order": 260,
                                "include": False,
                            },
                        ],
                    },
                ],
            },
        )
        # Written once; a session that already sent a system prompt gets none.
        self.assertEqual((copy["records"], copy["sentRecords"]), ([1, 1], 0))
        self.assertEqual(copy["emptyRecord"], {"v": 1, "services": []})
        # A copy made from the defaults is current: Update would change nothing (services-box-collapse R1).
        self.assertEqual(len(copy["get"]["updatable"]), 0)
        self.assertEqual(
            copy["firstStep"],
            part(1, "service alpha/a", "a") + part(2, "service beta/b1", "b1"),
        )
        self.assertEqual(copy["closedBeta"], part(1, "service alpha/a", "a"))

    def test_an_apply_marks_the_row_and_keeps_what_was_applied(self):
        r = self.r["refusals"]
        self.assertTrue(r["first"])
        expected = {
            "noOrder": (1, "missing-order", "section 2 has no order"),
            "badOrder": (
                1,
                "bad-order",
                "section 2: order must be an integer from 0 to 9999",
            ),
            "meetsService": (
                1,
                "duplicate-order",
                "order 150 is used by both section 2 and service alpha/a",
            ),
            "meetsClosedService": (
                0,
                "duplicate-order",
                "order 250 is used by both section 1 and service beta/b1",
            ),
            "twoRows": (
                2,
                "duplicate-order",
                "order 300 is used by both section 2 and section 3",
            ),
        }
        for name, (index, reason, detail) in expected.items():
            reply = r["refused"][name]
            self.assertEqual((reply["ok"], reply["error"]), (False, "invalid"), name)
            self.assertEqual(
                reply["issues"],
                [{"index": index, "reason": reason, "detail": detail}],
                name,
            )
        self.assertEqual(r["afterApplies"], {"same": True, "slotRecords": 1})

    def test_a_box_change_is_refused_with_the_fixed_text_and_writes_nothing(self):
        box = self.r["refusals"]["box"]
        expected = {
            "toSlot": "order 100 is used by both section 1 and service beta/b1",
            "toOpenService": "order 150 is used by both service alpha/a and service beta/b1",
            "badOrder": "service beta/b1: order must be an integer from 0 to 9999",
            "noOrder": "service beta/b1 has no order",
            "unknownSection": "this session has no such service section",
            "unknownService": "this session has no such service section",
        }
        for name, text in expected.items():
            self.assertEqual(box[name], {"error": text, "code": "BAD_REQUEST"}, name)
        self.assertEqual(self.r["refusals"]["sectionRecords"], 1)

    def test_invariant_1_slots_and_sections_together_stop_at_65536_bytes(self):
        total = self.r["refusals"]["total"]
        self.assertEqual(total["exactly"], {"ok": 2})
        self.assertEqual(
            total["over"],
            {
                "error": "the sections have 65537 bytes; the limit is 65536",
                "code": "BAD_REQUEST",
            },
        )
        self.assertTrue(total["same"])
        self.assertEqual(total["records"][0], total["records"][1])
        self.assertEqual(
            self.r["refusals"]["slotsOverWithSections"],
            {"ok": False, "error": "too-large", "total": 65538, "max": 65536},
        )

    def test_a_saved_change_moves_the_section_for_this_session_only(self):
        change = self.r["change"]
        self.assertEqual(
            change["moved"],
            {"id": "a", "title": "A", "text": "a", "order": 950, "include": True},
        )
        self.assertEqual(
            change["step"],
            part(1, "text", "one")
            + part(2, "text", "nine")
            + part(3, "service alpha/a", "a"),
        )
        self.assertEqual(
            change["other"],
            part(1, "service alpha/a", "a") + part(2, "service beta/b1", "b1"),
        )

    def test_a_clashing_preset_fails_alone(self):
        auto = self.r["autoClash"]
        self.assertEqual(
            auto["get"],
            {
                "ok": False,
                "error": "auto-apply-failed",
                "detail": "order 150 is used by both section 2 and service alpha/a",
            },
        )
        self.assertEqual(auto["step"], part(1, "service alpha/a", "a"))
        self.assertEqual(auto["slotRecords"], 0)

    def test_update_replaces_one_service_and_keeps_this_sessions_settings(self):
        update = self.r["update"]
        self.assertEqual(
            update["beforeUpdate"],
            part(1, "service alpha/a", "a") + part(2, "service beta/b2", "b2"),
        )
        self.assertEqual(
            update["beta"]["sections"],
            [
                {
                    "id": "b1",
                    "title": "B1",
                    "text": "b1 new",
                    "order": 255,
                    "include": False,
                },
                {
                    "id": "b3",
                    "title": "B3",
                    "text": "b3",
                    "order": 270,
                    "include": True,
                },
            ],
        )
        self.assertEqual(
            update["afterUpdate"],
            part(1, "service alpha/a", "a") + part(2, "service beta/b3", "b3"),
        )

    def test_a_removed_service_is_gone_and_a_new_registration_waits_for_update(self):
        update = self.r["update"]
        gone = part(1, "service beta/b3", "b3")
        self.assertEqual((update["removed"], update["reRegistered"]), (gone, gone))
        self.assertEqual(
            update["stale"],
            {
                "error": "this service has no instructions to update from",
                "code": "BAD_REQUEST",
            },
        )
        self.assertEqual(update["alphaCopies"], [True])
        self.assertEqual(
            update["afterBack"],
            part(1, "service alpha/a", "a again") + part(2, "service beta/b3", "b3"),
        )
        # Every copy is current after those updates: nothing is marked (services-box-collapse R1).
        self.assertEqual(update["updatable"], 0)
        self.assertEqual(
            update["plain"]["error"], "this service has no instructions to update from"
        )
        self.assertEqual(
            update["clash"]["error"],
            "order 150 is used by both service beta/b9 and service alpha/a",
        )

    def test_defaults_over_the_limit_are_brought_under_one_section_at_a_time(self):
        over = self.r["overAtCreation"]
        large = "the sections have {} bytes; the limit is 65536"
        self.assertEqual(over["start"]["step"], "")
        self.assertEqual(over["start"]["get"]["detail"], large.format(3 * 40960))
        self.assertEqual(over["first"], {"ok": 3})
        self.assertEqual(over["stillOver"]["step"], "")
        self.assertEqual(over["stillOver"]["get"]["detail"], large.format(2 * 40960))
        # Only a smaller total is written while over the limit.
        self.assertEqual(over["grow"]["error"], large.format(3 * 40960))
        self.assertEqual(over["sameSize"]["error"], large.format(2 * 40960))
        self.assertEqual(over["second"], {"ok": 3})
        self.assertTrue(over["get"])
        self.assertTrue(over["bytes"])

    def test_a_removed_services_copy_holds_its_order_until_taken_out(self):
        removed = self.r["removedCopy"]
        self.assertTrue(removed["step"])
        self.assertEqual(removed["held"]["issues"][0]["reason"], "duplicate-order")
        self.assertEqual(removed["listed"], [1, 0])
        self.assertTrue(removed["freed"])

    def test_an_unreadable_copy_keeps_the_last_sent_prompt(self):
        unreadable = self.r["unreadable"]
        self.assertEqual(
            unreadable["step"],
            "\n===== additional section 1: service alpha/a =====\nA\n",
        )
        self.assertEqual(unreadable["get"]["error"], "record-unreadable")
        self.assertIn("unsupported version", unreadable["get"]["detail"])
        self.assertEqual(unreadable["box"]["code"], "BAD_REQUEST")


if __name__ == "__main__":
    unittest.main()
