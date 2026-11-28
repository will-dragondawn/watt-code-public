"""system-prompt-slots AC-3 unit (with invariants 1 and 5), plus rendering and restore.

The built `PromptSlots` runs under Node against fake sessions whose logs are
plain event arrays and against slot files in a temporary directory:
- every refusal reason, each refusing the whole apply and keeping what was applied;
- the 65536-byte total: 65536 passes, 65537 is refused on the host;
- slot files replaced by a symlink, a hard link or a FIFO are refused within
  two seconds and their content never reaches the slot text (invariant 5);
- R2's rendering, and R6's restore from the log (sent, applied-but-not-sent,
  a record of another version: v1, service-instructions-prompt R5) and R7's
  auto-apply.
"""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"

SCRIPT = r"""
import { execFileSync } from 'node:child_process'
import { linkSync, mkdirSync, mkdtempSync, symlinkSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
const load = name => import(pathToFileURL(`${process.argv[1]}/${name}`).href)
const { PromptSlots } = await load('prompt-slots.js')
const { PROMPT_SLOTS_EVENT, renderSlots, parseSlotInputs } = await load('prompt-slots-protocol.js')
const root = process.argv[2]
let n = 0
const project = () => mkdtempSync(join(root, 'p-'))

/** A fake session: its log is an array; the host's record writer appends to it. */
function session(cwd, events = []) {
  return { header: { id: `s${++n}`, cwd }, events, snapshotEvents() { return this.events } }
}
const system = (s, text) => s.events.push({ type: 'system/message', seq: s.events.length, data: { message: { role: 'system', content: [{ type: 'text', text }] } } })
// No service sections here (service-instructions-prompt covers them): the copy is empty and every service is open.
const host = () => new PromptSlots((s, record) => { s.events.push({ type: PROMPT_SLOTS_EVENT, seq: s.events.length, data: structuredClone(record) }) }, () => [], () => true)
/** Orders 10, 20, ... by position: every slot must carry one. */
const o = slots => slots.map((slot, index) => ({ ...slot, order: (index + 1) * 10 }))
const records = s => s.events.filter(e => e.type === PROMPT_SLOTS_EVENT).length
const timed = call => { const begun = Date.now(); const value = call(); return { value, ms: Date.now() - begun } }
const out = {}

// Rendering (R2).
out.render = {
  none: renderSlots([]),
  two: renderSlots([{ source: 'text', content: 'Be terse.' }, { source: 'docs/role.md', content: 'Role\n' }]),
}

// Each refusal reason; the earlier apply stays in effect (R3).
{
  const dir = project()
  writeFileSync(join(dir, 'ok.md'), 'kept\n')
  mkdirSync(join(dir, 'a-dir'))
  writeFileSync(join(dir, 'latin1.txt'), Buffer.from([0x63, 0x61, 0x66, 0xe9]))
  writeFileSync(join(dir, 'empty.txt'), '')
  writeFileSync(join(dir, 'big.txt'), 'x'.repeat(65537))
  const h = host(); const s = session(dir)
  out.first = h.apply(s, o([{ kind: 'file', path: 'ok.md' }]))
  const before = h.slotsForStep(s)
  out.refused = {}
  for (const [name, slot] of Object.entries({
    missing: { kind: 'file', path: 'nope.md' },
    directory: { kind: 'file', path: 'a-dir' },
    notUtf8: { kind: 'file', path: 'latin1.txt' },
    empty: { kind: 'file', path: 'empty.txt' },
    tooLarge: { kind: 'file', path: 'big.txt' },
    emptyText: { kind: 'text', text: '' },
    emptyPath: { kind: 'file', path: '' },
  })) {
    out.refused[name] = h.apply(s, o([{ kind: 'text', text: 'fine' }, slot]))
  }
  out.afterRefusals = { same: h.slotsForStep(s) === before, records: records(s), get: h.get(s) }
}

// The total (invariant 1): 65536 bytes pass, 65537 are refused on the host.
{
  const dir = project()
  writeFileSync(join(dir, 'half.txt'), 'y'.repeat(32768))
  const h = host(); const s = session(dir)
  out.total = {
    exact: h.apply(s, o([{ kind: 'file', path: 'half.txt' }, { kind: 'text', text: 'z'.repeat(32768) }])),
    over: h.apply(s, o([{ kind: 'file', path: 'half.txt' }, { kind: 'text', text: 'z'.repeat(32768) + 'é' }])),
  }
  out.total.stillExact = h.slotsForStep(s).length
  out.total.records = records(s)
}

// Invariant 5: names replaced by a symlink, a hard link or a FIFO.
{
  const dir = project()
  const secretDir = mkdtempSync(join(root, 'secret-'))
  const SECRET = 'SECRET-CREDENTIAL-BYTES'
  writeFileSync(join(secretDir, 'credential'), SECRET)
  symlinkSync(join(secretDir, 'credential'), join(dir, 'link.md'))
  linkSync(join(secretDir, 'credential'), join(dir, 'hard.md'))
  execFileSync('mkfifo', [join(dir, 'pipe.md')])
  const h = host(); const s = session(dir)
  h.apply(s, o([{ kind: 'text', text: 'safe' }]))
  out.planted = {}
  for (const name of ['link.md', 'hard.md', 'pipe.md']) {
    const { value, ms } = timed(() => h.apply(s, o([{ kind: 'file', path: name }])))
    out.planted[name] = { reply: value, ms, leaked: h.slotsForStep(s).includes(SECRET) }
  }
}

// Restore from the log (R6).
{
  const dir = project()
  writeFileSync(join(dir, 'role.md'), 'You review code.\n')
  const SYSTEM = 'FIXED PROMPT'
  // Sent: content comes back from the system node, the file is not re-read.
  const h1 = host(); const s = session(dir)
  h1.apply(s, o([{ kind: 'text', text: 'Be terse.' }, { kind: 'file', path: 'role.md' }]))
  const applied = h1.slotsForStep(s)
  system(s, SYSTEM + applied)
  writeFileSync(join(dir, 'role.md'), 'Changed after it was sent.\n')
  const h2 = host()
  out.restoreSent = { equal: h2.slotsForStep(s) === applied, get: h2.get(s), check: h2.check(s) }
  // Applied but not sent, file unchanged: re-read and used.
  writeFileSync(join(dir, 'role.md'), 'Second version.\n')
  const h3 = host()
  h3.apply(s, o([{ kind: 'file', path: 'role.md' }]))
  const pending = h3.slotsForStep(s)
  out.restorePendingSame = { equal: host().slotsForStep(s) === pending }
  // Applied but not sent, file changed: the last sent slots go on, with the reason.
  writeFileSync(join(dir, 'role.md'), 'Third version.\n')
  const h4 = host()
  out.restorePendingChanged = { equal: h4.slotsForStep(s) === applied, get: h4.get(s) }
  // A record of another version is not restored.
  const t = session(dir)
  system(t, SYSTEM + renderSlots([{ source: 'text', content: 'older' }]))
  t.events.push({ type: PROMPT_SLOTS_EVENT, seq: t.events.length, data: { v: 1, slots: [] } })
  const h5 = host()
  out.restoreV1 = { slots: h5.slotsForStep(t), get: h5.get(t) }
  // An apply recovers.
  out.recovered = h5.apply(t, o([{ kind: 'text', text: 'new' }]))
  // An empty list sent: ''.
  const u = session(dir); const h6 = host()
  h6.apply(u, o([])); system(u, SYSTEM)
  out.restoreEmpty = host().slotsForStep(u)
  // A file with a byte order mark: the mark is not sent, and the record (the file's bytes) still restores.
  writeFileSync(join(dir, 'marked.md'), '\ufeffYou review code.\n')
  const m = session(dir); const h7 = host()
  h7.apply(m, o([{ kind: 'file', path: 'marked.md' }]))
  const marked = h7.slotsForStep(m)
  system(m, SYSTEM + marked)
  const h8 = host()
  out.restoreMarked = { sent: marked, equal: h8.slotsForStep(m) === marked, get: h8.get(m), check: h8.check(m) }
}

// Auto-apply (R7) and the stale check (R9).
{
  const dir = project()
  writeFileSync(join(dir, 'p.md'), 'preset text')
  const h = host()
  const fresh = session(dir); h.autoApply(fresh, o([{ kind: 'file', path: 'p.md' }]))
  const forked = session(dir); system(forked, 'FIXED'); h.autoApply(forked, o([{ kind: 'file', path: 'p.md' }]))
  const missing = session(dir); h.autoApply(missing, o([{ kind: 'file', path: 'gone.md' }]))
  out.auto = {
    fresh: { get: h.get(fresh), slots: h.slotsForStep(fresh), records: records(fresh) },
    forked: { get: h.get(forked), records: records(forked) },
    missing: { get: h.get(missing), slots: h.slotsForStep(missing), records: records(missing) },
  }
  writeFileSync(join(dir, 'p.md'), 'edited')
  const staleBeforeCheck = h.get(fresh).stale
  const checked = h.check(fresh)
  h.apply(fresh, o([{ kind: 'file', path: 'p.md' }]))
  out.stale = { beforeCheck: staleBeforeCheck, checked: checked.stale, afterApply: h.get(fresh).stale }
}

// Request parsing is strict.
out.parse = {}
for (const [name, value] of Object.entries({ extra: [{ kind: 'text', text: 'a', more: 1 }], kind: [{ kind: 'url', path: 'x' }], notArray: { kind: 'text', text: 'a' } })) {
  try { parseSlotInputs(value); out.parse[name] = 'accepted' } catch (error) { out.parse[name] = 'refused' }
}
console.log(JSON.stringify(out))
"""


@unittest.skipUnless(
    (DIST / "prompt-slots.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class SystemPromptSlotsAc3ApplyUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as root:
            completed = subprocess.run(
                ["node", "--input-type=module", "-e", SCRIPT, str(DIST), root],
                capture_output=True,
                text=True,
                timeout=60,
            )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.r = json.loads(completed.stdout)

    def test_rendering_is_r2_and_empty_without_slots(self):
        self.assertEqual(self.r["render"]["none"], "")
        self.assertEqual(
            self.r["render"]["two"],
            "\n===== additional section 1: text =====\nBe terse.\n"
            "\n===== additional section 2: docs/role.md =====\nRole\n",
        )

    def test_each_reason_refuses_the_whole_apply(self):
        expected = {
            "missing": "not-found",
            "directory": "not-a-file",
            "notUtf8": "not-utf8",
            "empty": "empty",
            "tooLarge": "too-large",
            "emptyText": "empty",
            "emptyPath": "empty",
        }
        for name, reason in expected.items():
            reply = self.r["refused"][name]
            self.assertEqual(reply["ok"], False, name)
            self.assertEqual(reply["error"], "invalid", name)
            self.assertEqual(
                [(i["index"], i["reason"]) for i in reply["issues"]],
                [(1, reason)],
                name,
            )

    def test_a_refused_apply_keeps_what_was_applied(self):
        self.assertTrue(self.r["first"]["ok"])
        after = self.r["afterRefusals"]
        self.assertTrue(after["same"])
        self.assertEqual(after["records"], 1)
        self.assertEqual(
            after["get"]["slots"], [{"kind": "file", "path": "ok.md", "order": 10}]
        )

    def test_the_total_limit_is_65536_bytes_on_the_host(self):
        total = self.r["total"]
        self.assertTrue(total["exact"]["ok"])
        self.assertEqual(total["exact"]["total"], 65536)
        self.assertEqual(
            total["over"],
            {"ok": False, "error": "too-large", "total": 65538, "max": 65536},
        )
        self.assertEqual(total["records"], 1)
        self.assertGreater(total["stillExact"], 65536)

    def test_planted_names_are_refused_promptly_and_never_read(self):
        for name in ("link.md", "hard.md", "pipe.md"):
            item = self.r["planted"][name]
            self.assertEqual(item["reply"]["issues"][0]["reason"], "not-a-file", name)
            self.assertLess(item["ms"], 2000, name)
            self.assertFalse(item["leaked"], name)

    def test_sent_slots_come_back_from_the_log_not_the_file(self):
        restored = self.r["restoreSent"]
        self.assertTrue(restored["equal"])
        self.assertEqual(
            restored["get"]["slots"],
            [
                {"kind": "text", "text": "Be terse.", "order": 10},
                {"kind": "file", "path": "role.md", "order": 20},
            ],
        )
        self.assertEqual(restored["get"]["stale"], [])
        self.assertEqual(restored["check"]["stale"], [1])

    def test_applied_but_not_sent_is_reread_and_hash_checked(self):
        self.assertTrue(self.r["restorePendingSame"]["equal"])
        changed = self.r["restorePendingChanged"]
        self.assertTrue(changed["equal"])
        self.assertEqual(changed["get"]["error"], "record-unreadable")
        self.assertIn("changed after it was applied", changed["get"]["detail"])

    def test_a_record_of_another_version_is_not_restored(self):
        v1 = self.r["restoreV1"]
        self.assertEqual(
            v1["slots"], "\n===== additional section 1: text =====\nolder\n"
        )
        self.assertEqual(v1["get"]["error"], "record-unreadable")
        self.assertIn("version 1, not 2", v1["get"]["detail"])
        self.assertTrue(self.r["recovered"]["ok"])
        self.assertEqual(self.r["restoreEmpty"], "")

    def test_a_file_with_a_byte_order_mark_is_restored(self):
        marked = self.r["restoreMarked"]
        self.assertEqual(
            marked["sent"],
            "\n===== additional section 1: marked.md =====\nYou review code.\n",
        )
        self.assertTrue(marked["equal"])
        self.assertTrue(marked["get"]["ok"])
        self.assertEqual(marked["check"]["stale"], [])

    def test_auto_apply_only_for_a_session_that_never_sent(self):
        auto = self.r["auto"]
        self.assertTrue(auto["fresh"]["get"]["ok"])
        self.assertEqual(
            auto["fresh"]["slots"],
            "\n===== additional section 1: p.md =====\npreset text\n",
        )
        self.assertEqual(auto["fresh"]["records"], 1)
        self.assertEqual(auto["forked"]["records"], 0)
        self.assertEqual(auto["forked"]["get"]["slots"], [])
        self.assertEqual(auto["missing"]["get"]["error"], "auto-apply-failed")
        self.assertEqual(auto["missing"]["slots"], "")
        self.assertEqual(auto["missing"]["records"], 0)

    def test_stale_is_found_only_by_a_check_and_cleared_by_apply(self):
        self.assertEqual(
            self.r["stale"], {"beforeCheck": [], "checked": [0], "afterApply": []}
        )

    def test_requests_are_parsed_strictly(self):
        self.assertEqual(set(self.r["parse"].values()), {"refused"})


if __name__ == "__main__":
    unittest.main()
