"""services-box-collapse AC-2 unit (R1, R2): `updatable` is exactly "Update would change this session's copy".

The built host module runs under Node against fake sessions whose logs are plain event
arrays. One case per line of R2's two lists, both with the same registry helpers: `alpha`
(section `a`) and `beta` (section `b1`).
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
const { ServiceSections } = await load('service-sections.js')
const { SERVICE_SECTIONS_EVENT } = await load('service-sections-protocol.js')
const id = n => `sr1_${String(n).repeat(8)}-${String(n).repeat(4)}-4${String(n).repeat(3)}-8${String(n).repeat(3)}-${String(n).repeat(12)}`
const A = id(1), B = id(2), A2 = id(3)
const text = (order, value = 'x') => ({ kind: 'text', text: value, order })
const section = (sid, order, include = true, body = sid, title = sid.toUpperCase()) => ({ id: sid, title, text: body, order, include })
const offered = (sid, body = sid, title = sid.toUpperCase()) => ({ id: sid, title, text: body })
const service = (name, registrationId, sections, sectionDefaults) => ({ v: 6, defaultOn: true, kind: 'host', name, registrationId, addedAt: '2026-01-01T00:00:00.000Z', scan: null, instructions: sections === null ? null : { sections }, sectionDefaults })
const copy = (registrationId, name, sections) => ({ registrationId, name, sections })
const ALPHA = (sectionDefaults = { a: { order: 150, include: true } }, sections = [offered('a')]) => service('alpha', A, sections, sectionDefaults)
const BETA = () => service('beta', B, [offered('b1')], { b1: { order: 250, include: true } })
const names = ids => ids.map(item => item === A ? 'alpha' : item === B ? 'beta' : item === A2 ? 'alpha under an old id' : item)
let n = 0
const session = events => ({ header: { id: `s${++n}`, cwd: '/nowhere' }, events, snapshotEvents() { return this.events } })
/** A host over `services` and the session whose newest copy record is `copies` (null: no record at all). */
function box(services, copies) {
  const sections = new ServiceSections((s, record) => { s.events.push({ type: SERVICE_SECTIONS_EVENT, seq: s.events.length, data: structuredClone(record) }) }, () => services)
  const held = copies === null ? [] : [{ type: SERVICE_SECTIONS_EVENT, seq: 0, data: { v: 1, services: structuredClone(copies) } }]
  return { sections, session: session(held) }
}
const updatable = (services, copies) => {
  const h = box(services, copies)
  return names(h.sections.get(h.session).updatable)
}
const out = {}

// R2: the cases that count as a difference.
out.different = {
  absent: updatable([ALPHA()], []),
  textChanged: updatable([ALPHA()], [copy(A, 'alpha', [section('a', 150, true, 'old')])]),
  titleChanged: updatable([ALPHA()], [copy(A, 'alpha', [section('a', 150, true, 'a', 'Old rules')])]),
  addedWithDefaultOrder: updatable([ALPHA({ a: { order: 150, include: true }, b: { order: 160, include: true } }, [offered('a'), offered('b')])], [copy(A, 'alpha', [section('a', 150)])]),
  removed: updatable([ALPHA()], [copy(A, 'alpha', [section('a', 150), section('c', 170)])]),
  oldCopyUnderTheSameName: updatable([ALPHA()], [copy(A2, 'alpha', [section('a', 150)])]),
  removedServiceStillRegistered: updatable([ALPHA(), service('plain', B, null, {})], []),
}

// R2: the cases that do not.
out.same = {
  noDefaultOrderAndNoCopy: updatable([service('alpha', A, [offered('a')], {})], []),
  emptyCopyWithoutDefaultOrder: updatable([service('alpha', A, [offered('a')], {})], [copy(A, 'alpha', [])]),
  sessionChangedTheOrder: updatable([ALPHA()], [copy(A, 'alpha', [section('a', 300)])]),
  sessionChangedInclude: updatable([ALPHA()], [copy(A, 'alpha', [section('a', 150, false)])]),
  copiedDefaultOrderChanged: updatable([ALPHA({ a: { order: 400, include: true } })], [copy(A, 'alpha', [section('a', 150)])]),
  copiedDefaultIncludeChanged: updatable([ALPHA({ a: { order: 150, include: false } })], [copy(A, 'alpha', [section('a', 150, true)])]),
  addedWithoutDefaultOrder: updatable([ALPHA({ a: { order: 150, include: true } }, [offered('a'), offered('b')])], [copy(A, 'alpha', [section('a', 150)])]),
  sectionsReordered: updatable([service('alpha', A, [offered('a'), offered('b')], { a: { order: 150, include: true }, b: { order: 160, include: true } })], [copy(A, 'alpha', [section('b', 160), section('a', 150)])]),
  copiesReordered: updatable([ALPHA(), BETA()], [copy(B, 'beta', [section('b1', 250)]), copy(A, 'alpha', [section('a', 150)])]),
  serviceWithNoSections: updatable([service('plain', B, null, {})], []),
}

// R1 on .set and .update: the answers agree with the copy they hold.
{
  const h = box([ALPHA({ a: { order: 150, include: true }, b: { order: 160, include: true } }, [offered('a'), offered('b')])], [copy(A, 'alpha', [section('a', 150), section('b', 160, true, 'old', 'B')])])
  const before = names(h.sections.get(h.session).updatable)
  const changed = h.sections.set(h.session, [], A, 'a', 300, true)
  const updated = h.sections.update(h.session, [], A)
  out.answers = {
    before,
    afterSet: names(changed.updatable),
    afterUpdate: names(updated.updatable),
    updatedSections: updated.copies[0].sections.map(item => [item.id, item.order, item.text]),
    keys: Object.keys(changed).sort(),
  }
}

// R1: an Update the sequence refuses changes nothing, and the service stays marked.
{
  const h = box([ALPHA()], [])
  let refused = null
  try { h.sections.update(h.session, [text(150)], A) } catch (error) { refused = error.message }
  const after = h.sections.get(h.session)
  out.refused = { refused, updatable: names(after.updatable), copies: after.copies.length, keys: Object.keys(after).sort() }
}

process.stdout.write(JSON.stringify(out))
"""


@unittest.skipUnless(
    (DIST / "service-sections.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class ServicesBoxCollapseAc2Updatable(unittest.TestCase):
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

    def test_a_differing_copy_is_listed(self):
        for case in (
            "absent",
            "textChanged",
            "titleChanged",
            "addedWithDefaultOrder",
            "removed",
            "oldCopyUnderTheSameName",
            "removedServiceStillRegistered",
        ):
            with self.subTest(case=case):
                self.assertEqual(self.r["different"][case], ["alpha"], case)

    def test_a_copy_only_the_session_changed_is_not_listed(self):
        for case in (
            "noDefaultOrderAndNoCopy",
            "emptyCopyWithoutDefaultOrder",
            "sessionChangedTheOrder",
            "sessionChangedInclude",
            "copiedDefaultOrderChanged",
            "copiedDefaultIncludeChanged",
            "addedWithoutDefaultOrder",
            "sectionsReordered",
            "copiesReordered",
            "serviceWithNoSections",
        ):
            with self.subTest(case=case):
                self.assertEqual(self.r["same"][case], [], case)

    def test_set_and_update_answer_with_the_same_rule(self):
        answers = self.r["answers"]
        self.assertEqual(answers["before"], ["alpha"])
        # The session's own order change is not a difference.
        self.assertEqual(answers["afterSet"], ["alpha"])
        # Update takes the service's text and keeps the session's order: nothing is left to update.
        self.assertEqual(answers["afterUpdate"], [])
        self.assertEqual(
            answers["updatedSections"],
            [["a", 300, "a"], ["b", 160, "b"]],
        )

    def test_a_refused_update_leaves_the_service_updatable(self):
        refused = self.r["refused"]
        self.assertEqual(
            refused["refused"],
            "order 150 is used by both section 1 and service alpha/a",
        )
        self.assertEqual(refused["updatable"], ["alpha"])
        self.assertEqual(refused["copies"], 0)

    def test_the_reply_keeps_its_two_keys(self):
        self.assertEqual(self.r["answers"]["keys"], ["copies", "updatable"])
        self.assertEqual(self.r["refused"]["keys"], ["copies", "updatable"])


if __name__ == "__main__":
    unittest.main()
