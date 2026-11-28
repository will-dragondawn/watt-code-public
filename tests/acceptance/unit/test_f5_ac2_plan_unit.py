"""F5 AC-2 unit: planSwap, checkRanges, the placeholder template and parseSwapSettings.

Literal logs cover the watermarks, the two segments, keepCycles, extension and
merging; a property test drives random logs through repeated planning and
asserts the invariants on every decision; hand-built bad ranges must be refused
by checkRanges. The settings parser's rejections belong to AC-5.
"""

import json
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
HELPER = Path(__file__).resolve().parent / "helpers" / "f5_log.mjs"

SCRIPT = r"""
import { pathToFileURL } from 'node:url'
const load = name => import(pathToFileURL(`${process.argv[1]}/${name}`).href)
const { foldLedger, releasable } = await load('swap-ledger.js')
const { planSwap, parseSwapSettings, DEFAULT_SWAP_SETTINGS } = await load('swap-plan.js')
const { checkRanges, placeholderText, SwapStuckError, SWAP_STUCK_MESSAGE, SWAP_SOURCE_KIND, swapBeforeStep: hostSwap } = await load('swap.js')
/** The host call with the 10,000-token window every literal log declares. */
const swapBeforeStep = (s, entering, cfg, window = 10000) => hostSwap(s, entering, cfg, window)
const { log } = await import(pathToFileURL(process.argv[2]).href)
const OK = input => ({ v: 1, status: 'ok', input, usage: { inputTokens: input }, provider: 'p', model: 'm', latencyMs: 5 })
const HUMAN = text => ({ id: 'h', role: 'user', content: [{ type: 'text', text }], source: { kind: 'user' } })
const settings = (highPercent, lowPercent, keepCycles) => ({ v: 2, highPercent, lowPercent, keepCycles })
const plan = (l, s, entering = []) => planSwap({ ledger: foldLedger(l.events), surface: l.surface(), events: l.events, entering, settings: s })
/** Apply a decision the way the host does, through swapBeforeStep's own append. */
const session = l => ({ snapshotEvents: () => l.events, surface: { get nodes() { return l.surface() } }, append(inputs) { for (const [type, data, opts] of inputs) { if (type === 'compaction/prune') l.prune(data.shadowedSeqs, data.shadowedTokenCount); else l.events.push({ type, seq: l.events.length, time: 0, data, surfaceOp: opts.surfaceOp, sourceEventSeqs: opts.sourceEventSeqs }) } } })
const texts = l => l.surface().map(seq => { const e = l.events[seq]; return e.type === 'user/message' ? e.data.content[0].text : e.type })
const out = {}

// A first turn: window 10,000; base 1,000; five tool cycles of 1,000 each after a 1,000 first message.
function firstTurn() {
  const l = log(); l.system(); l.user('task'); l.header(); l.context(10000); l.probe(OK(1000))
  for (let i = 0; i < 5; i += 1) l.cycle(2000 + 1000 * i, `c${i}`)
  return l
}
{
  const l = firstTurn()
  out.belowHigh = plan(l, settings(70, 20, 1)).kind                       // 6,000 < 7,000
  out.noWindow = (() => { const n = log(); n.system(); n.user('t'); n.header(); n.context(); n.cycle(9000, 'a'); n.cycle(9500, 'b'); return plan(n, settings(60, 20, 1)).kind })()
  out.noUsage = (() => { const n = log(); n.system(); n.user('t'); return plan(n, settings(60, 20, 1)).kind })()
  // High 60 -> swap; low 20 -> need 6,000 - 2,000 = 4,000. Cycle 0 holds the human message: only the back segment moves.
  const decision = plan(l, settings(60, 20, 1))
  out.backOnly = decision
  out.backOnlyCycles = foldLedger(l.events).cycles.map(c => ({ index: c.index, seqs: c.seqs, tokens: c.tokens }))
  // keepCycles 1 keeps the newest (open) cycle only.
  out.keepOneLeavesOpen = decision.ranges.every(r => !r.shadowedSeqs.some(seq => foldLedger(l.events).cycles.at(-1).seqs.includes(seq)))
  // Low 50 -> need 1,000: one cycle is enough.
  out.needOne = plan(l, settings(60, 50, 1))
  // keepCycles 2: the open cycle 5 and cycle 4 stay.
  out.keepTwo = plan(l, settings(60, 20, 2))
  // keepCycles 5: cycles 1-5 stay and cycle 0 is protected, so nothing is left to move.
  out.stuck = plan(l, settings(60, 20, 5)).kind
  out.keepFour = plan(l, settings(60, 20, 4))
}
{ // Cycles are counted, not messages: keepCycles 3 keeps the open cycle (11 members) and the two before it.
  const l = log(); l.system(); l.user('task'); l.header(); l.context(10000); l.probe(OK(1000))
  l.cycle(2000, 'a'); l.cycle(3000, 'b'); l.cycle(4000, 'c'); l.cycle(7000, 'd'); l.assistant(8000); for (let i = 0; i < 10; i += 1) l.user(`n${i}`, 'watt-code-steer')
  out.keepThreeBigOpen = { decision: plan(l, settings(60, 20, 3)), sizes: foldLedger(l.events).cycles.map(c => c.seqs.length) }
}
{ // Only cycles not yet swapped are counted: after cycles 1-2 left, keepCycles 3 keeps 5, 6 and the open 7.
  const l = firstTurn(); const s = session(l)
  swapBeforeStep(s, [], settings(60, 40, 3))                                    // need 2,000: cycles 1-2
  l.header(); l.cycle(6500, 'c5'); l.cycle(7000, 'c6')
  out.keepCountsUnswapped = { decision: plan(l, settings(60, 20, 3)), swapped: foldLedger(l.events).cycles.filter(c => c.swapped).map(c => c.index) }
}
{ // Three turns: back block, extension, then merging into the front.
  const l = firstTurn()
  const s = session(l)
  const stages = {}
  swapBeforeStep(s, [], settings(60, 50, 1)); stages.first = texts(l)           // back block: cycle 1
  stages.noSecondSwapWithoutUsage = plan(l, settings(60, 50, 1)).kind
  l.header(); l.cycle(6500, 'c5')                                               // still above high
  swapBeforeStep(s, [], settings(60, 50, 1)); stages.extended = texts(l)        // same block grows
  stages.pruneTokens = l.events.filter(e => e.type === 'compaction/prune').map(e => e.data.shadowedTokenCount)
  l.header(); l.assistant(6200)                                                 // turn 1 ends
  // Turn 2: a new human message enters; the first swap of the turn takes cycle 0 and absorbs the old back block.
  const entering = [HUMAN('second task')]
  stages.turn2Plan = plan(l, settings(60, 20, 1), entering)
  stages.cycleZeroSeqs = foldLedger(l.events).cycles[0].seqs
  swapBeforeStep(s, entering, settings(60, 20, 1)); stages.turn2 = texts(l)
  l.user('second task'); l.header(); l.cycle(7000, 'd0'); l.cycle(7500, 'd1'); l.cycle(8000, 'd2')
  swapBeforeStep(s, [], settings(60, 50, 1)); stages.turn2Back = texts(l)       // front block + a new back block
  l.header(); l.assistant(6100)
  // Turn 3: the front range covers turn 2's back block; one placeholder remains.
  const third = [HUMAN('third task')]
  swapBeforeStep(s, third, settings(60, 20, 1)); stages.turn3 = texts(l)
  stages.placeholders = l.events.filter(e => e.type === 'user/message' && e.data.source.kind === SWAP_SOURCE_KIND).map(e => ({ text: e.data.content[0].text, length: e.data.content[0].text.length, summary: e.data.source.summary, form: e.data.source.form, ids: e.data.id.split(':')[1] }))
  stages.ledger = foldLedger(l.events).cycles.map(c => [c.index, c.state, c.tokens, c.swapped])
  out.turns = stages
}
{ // A fixed node inside the oldest cycle truncates the segment: stuck, and the host throws the fixed error.
  const l = log(); l.system(); l.user('task'); l.header(); l.context(10000); l.probe(OK(1000))
  l.assistant(2000); l.developer(); l.user('s', 'watt-code-steer'); l.cycle(7000, 'b'); l.cycle(8000, 'c')
  out.fixedNode = plan(l, settings(60, 20, 1)).kind
  const before = l.events.length
  try { swapBeforeStep(session(l), [], settings(60, 20, 1)); out.stuckThrow = 'no error' } catch (error) { out.stuckThrow = { isStuck: error instanceof SwapStuckError, exact: error.message === SWAP_STUCK_MESSAGE, appended: l.events.length - before } }
  // A developer/message between two cycles ends the range before it.
  const m = log(); m.system(); m.user('task'); m.header(); m.context(10000); m.probe(OK(1000))
  const first = m.cycle(2000, 'a'); m.developer(); m.cycle(6000, 'b'); m.cycle(7000, 'c'); m.cycle(8000, 'd')
  out.fixedBetween = { decision: plan(m, settings(60, 20, 1)), first }
}
{ // checkRanges: every hand-built bad range is refused and nothing is appended.
  const l = firstTurn()
  const ledger = foldLedger(l.events); const surface = l.surface(); const cycles = ledger.cycles
  const span = (from, to) => { const i = surface.indexOf(from); const j = surface.indexOf(to); return { startSeq: from, endSeq: to, shadowedSeqs: surface.slice(i, j + 1), firstCycle: 0, lastCycle: 0, tokens: 0 } }
  const attempt = (ranges, entering = [], on = l) => { const before = on.events.length; try { checkRanges(ranges, foldLedger(on.events), on.surface(), on.events, entering); return 'accepted' } catch (error) { return on.events.length === before ? error.message : 'log changed' } }
  const good = span(cycles[1].seqs[0], cycles[2].seqs.at(-1))
  const two = log(); two.system(); two.user('t'); two.header(); two.context(10000); const ca = two.cycle(2000, 'a'); const cb = two.cycle(3000, 'b'); const cc = two.cycle(4000, 'c'); two.cycle(5000, 'd'); two.cycle(6000, 'e'); two.user('t2'); two.cycle(7000, 'f'); two.cycle(8000, 'g'); two.cycle(9000, 'h')
  two.swap(ca, 1); two.swap(cc, 1)
  const twoSurface = two.surface(); const fSeqs = foldLedger(two.events).cycles.find(c => c.seqs.includes(two.events.findLast(e => e.type === 'tool/result' && e.data.message.toolCallId === 'f').seq)).seqs
  out.refused = {
    good: attempt([good]),
    currentHuman: attempt([span(cycles[0].seqs[0], cycles[1].seqs.at(-1))]),
    splitPair: attempt([span(cycles[1].seqs[0], cycles[1].seqs[0])]),
    splitPairResult: attempt([span(cycles[1].seqs[1], cycles[2].seqs.at(-1))]),
    newest: attempt([span(cycles[4].seqs[0], cycles[5].seqs.at(-1))]),
    system: attempt([span(surface[0], cycles[1].seqs.at(-1))], [HUMAN('next')]),
    wrongSeqs: attempt([{ ...good, shadowedSeqs: good.shadowedSeqs.slice(1) }]),
    overlap: attempt([good, good]),
    notOnSurface: attempt([{ ...good, startSeq: 9999 }]),
    thirdPlaceholder: attempt([{ startSeq: fSeqs[0], endSeq: fSeqs.at(-1), shadowedSeqs: twoSurface.slice(twoSurface.indexOf(fSeqs[0]), twoSurface.indexOf(fSeqs.at(-1)) + 1), firstCycle: 0, lastCycle: 0, tokens: 0 }], [], two),
  }
  void cb
}
{ // Review fixes.
  // The window is the selected model's, not the log's: a bigger model does not swap, a smaller one does, an unknown one never.
  const big = firstTurn(); const beforeBig = big.events.length
  hostSwap(session(big), [], settings(60, 20, 1), 100000)
  const small = log(); small.system(); small.user('task'); small.header(); small.context(100000); small.probe(OK(1000))
  for (let i = 0; i < 5; i += 1) small.cycle(2000 + 1000 * i, `c${i}`)
  const beforeSmall = small.events.length
  hostSwap(session(small), [], settings(60, 20, 1), 10000)
  const unknown = firstTurn(); const beforeUnknown = unknown.events.length
  hostSwap(session(unknown), [], settings(60, 20, 1), null)
  out.window = { bigger: big.events.length - beforeBig, smaller: small.events.length - beforeSmall, unknown: unknown.events.length - beforeUnknown, smallerText: texts(small)[2] }
  // A call id reused in a later step: each result pairs with the nearest earlier call.
  const reuse = log(); reuse.system(); reuse.user('task'); reuse.header(); reuse.context(10000); reuse.probe(OK(1000))
  for (let i = 0; i < 5; i += 1) reuse.cycle(2000 + 1000 * i, 'call_0')
  const reuseBefore = reuse.events.length
  try { hostSwap(session(reuse), [], settings(60, 20, 1), 10000); out.reusedId = { appended: reuse.events.length - reuseBefore, surface: texts(reuse).slice(0, 4) } } catch (error) { out.reusedId = { error: error.message } }
  const rl = foldLedger(reuse.events)
  const half = log(); half.system(); half.user('task'); half.header(); half.context(10000); for (let i = 0; i < 4; i += 1) half.cycle(2000 + 1000 * i, 'call_0')
  const hs = half.surface(); const hc = foldLedger(half.events).cycles
  try { checkRanges([{ startSeq: hc[1].seqs[0], endSeq: hc[1].seqs[0], shadowedSeqs: [hc[1].seqs[0]], firstCycle: 1, lastCycle: 1, tokens: 0 }], foldLedger(half.events), hs, half.events, []); out.reusedIdSplit = 'accepted' } catch (error) { out.reusedIdSplit = error.message }
  void rl
  // A developer message between the members of the protected cycle: the back segment starts after its last member.
  const split = log(); split.system(); split.user('task'); split.developer(); split.user('ctx', 'runtime-context'); split.header(); split.context(10000); split.probe(OK(1000))
  const b1 = split.cycle(3000, 'a'); split.cycle(5500, 'b'); split.cycle(8000, 'c')
  out.splitProtected = { decision: plan(split, settings(60, 55, 1)), first: b1, cycles: foldLedger(split.events).cycles.map(c => [c.index, c.tokens, c.holdsFixedNode]) }
}
out.placeholder = { a: placeholderText(12, 47), b: placeholderText(0, 0), c: placeholderText(999998, 999999), lengths: [placeholderText(12, 47), placeholderText(0, 0), placeholderText(3, 999999)].map(t => t.length) }
out.defaults = DEFAULT_SWAP_SETTINGS
const rejects = value => { try { parseSwapSettings(value); return false } catch { return true } }
out.settings = {
  ok: parseSwapSettings({ v: 2, highPercent: 12.5, lowPercent: 5, keepCycles: 3 }),
  edges: [parseSwapSettings({ v: 2, highPercent: 99.9, lowPercent: 0.1, keepCycles: 1 }), parseSwapSettings({ v: 2, highPercent: 50, lowPercent: 49.9, keepCycles: 1000 })].length,
  rejected: {
    version1: rejects({ v: 1, highPercent: 60, lowPercent: 20, keepCycles: 5 }),
    version1Record: rejects({ v: 1, highPercent: 60, lowPercent: 20, keepRecent: 10 }),
    oldField: rejects({ v: 2, highPercent: 60, lowPercent: 20, keepRecent: 10 }),
    version3: rejects({ v: 3, highPercent: 60, lowPercent: 20, keepCycles: 5 }),
    extra: rejects({ v: 2, highPercent: 60, lowPercent: 20, keepCycles: 5, mode: 'x' }),
    missing: rejects({ v: 2, highPercent: 60, lowPercent: 20 }),
    highTooBig: rejects({ v: 2, highPercent: 100, lowPercent: 20, keepCycles: 5 }),
    lowTooSmall: rejects({ v: 2, highPercent: 60, lowPercent: 0, keepCycles: 5 }),
    lowNotBelowHigh: rejects({ v: 2, highPercent: 20, lowPercent: 20, keepCycles: 5 }),
    lowAboveHigh: rejects({ v: 2, highPercent: 20, lowPercent: 30, keepCycles: 5 }),
    nan: rejects({ v: 2, highPercent: NaN, lowPercent: 20, keepCycles: 5 }),
    infinite: rejects({ v: 2, highPercent: Infinity, lowPercent: 20, keepCycles: 5 }),
    stringPercent: rejects({ v: 2, highPercent: '60', lowPercent: 20, keepCycles: 5 }),
    fractionalKeep: rejects({ v: 2, highPercent: 60, lowPercent: 20, keepCycles: 2.5 }),
    zeroKeep: rejects({ v: 2, highPercent: 60, lowPercent: 20, keepCycles: 0 }),
    negativeKeep: rejects({ v: 2, highPercent: 60, lowPercent: 20, keepCycles: -1 }),
    keepTooBig: rejects({ v: 2, highPercent: 60, lowPercent: 20, keepCycles: 1001 }),
    boolKeep: rejects({ v: 2, highPercent: 60, lowPercent: 20, keepCycles: true }),
    array: rejects([1]),
    nothing: rejects(null),
  },
}

// Property test: random sessions, planning before every step; every decision is checked independently.
{
  let state = 20261118
  const random = (n) => { state = (state * 1103515245 + 12345) % 2147483648; return state % n }
  const problems = []
  let swaps = 0; let stucks = 0; let decisions = 0; let keptCycles = 0
  for (let run = 0; run < 300 && problems.length === 0; run += 1) {
    const l = log(); const s = session(l)
    const cfg = settings(30 + random(50), 5 + random(20), 1 + random(8))
    const window = 4000 + random(8000)
    l.system(); l.header(); l.context(window)
    if (random(4) !== 0) l.probe(OK(500))
    let input = 600; let pendingHuman = HUMAN('t0'); let id = 0
    for (let step = 0; step < 40 && problems.length === 0; step += 1) {
      const entering = pendingHuman === null ? [] : [pendingHuman]
      const ledger = foldLedger(l.events); const surface = l.surface()
      const decision = planSwap({ ledger, surface, events: l.events, entering, settings: cfg })
      decisions += 1
      const fail = reason => problems.push({ run, step, reason, decision })
      if (decision.kind === 'swap') {
        swaps += 1
        const guardedIndex = entering.length > 0 ? ledger.cycles.length - 1 : ledger.cycles.findLast(c => c.seqs.some(seq => l.events[seq].type === 'user/message' && l.events[seq].data.source.kind === 'user'))?.index ?? ledger.cycles.length - 1
        const banned = new Set([...ledger.cycles[guardedIndex].seqs, ...ledger.cycles.at(-1).seqs])
        // After the protected cycle, the newest keepCycles cycles not yet swapped stay.
        const keptRecent = ledger.cycles.filter(c => !c.swapped).slice(-cfg.keepCycles).filter(c => c.index > guardedIndex)
        keptCycles += keptRecent.length
        if (decision.ranges.length < 1 || decision.ranges.length > 2) fail('range count')
        const covered = new Set()
        for (const range of decision.ranges) {
          const i = surface.indexOf(range.startSeq); const j = surface.indexOf(range.endSeq)
          if (i < 0 || j < i) { fail('not a span'); continue }
          if (JSON.stringify(surface.slice(i, j + 1)) !== JSON.stringify(range.shadowedSeqs)) fail('shadowedSeqs differ from the span')
          for (const seq of range.shadowedSeqs) {
            const type = l.events[seq].type
            if (type === 'system/message' || type === 'developer/message') fail('covers a fixed node')
            if (banned.has(seq)) fail('covers a protected or open cycle')
            if (keptRecent.some(c => c.seqs.includes(seq))) fail('covers one of the newest keepCycles cycles')
            covered.add(seq)
          }
          const fresh = ledger.cycles.filter(c => !c.swapped && c.seqs.some(seq => covered.has(seq)) && c.seqs.every(seq => range.shadowedSeqs.includes(seq)))
          if (range.tokens !== fresh.reduce((sum, c) => sum + releasable(c), 0)) fail('tokens are not the releasable sum')
          if (fresh.length === 0) fail('range without a new cycle')
        }
        for (const cycle of ledger.cycles) { const inside = cycle.seqs.filter(seq => covered.has(seq)).length; if (inside !== 0 && inside !== cycle.seqs.length) fail('half a cycle') }
        const calls = new Map(); for (const seq of surface) { const e = l.events[seq]; if (e.type === 'assistant/message') for (const b of e.data.message.content) calls.set(b.id, seq) }
        for (const seq of surface) { const e = l.events[seq]; if (e.type === 'tool/result' && covered.has(seq) !== covered.has(calls.get(e.data.message.toolCallId))) fail('half a tool pair') }
        const left = surface.filter(seq => !covered.has(seq) && l.events[seq].type === 'user/message' && l.events[seq].data.source.kind === SWAP_SOURCE_KIND).length
        if (left + decision.ranges.length > 2) fail('more than two placeholders')
        try { swapBeforeStep(s, entering, cfg, window) } catch (error) { fail('host refused: ' + error.message) }
        const after = l.surface().filter(seq => l.events[seq].type === 'user/message' && l.events[seq].data.source.kind === SWAP_SOURCE_KIND).length
        if (after > 2) fail('surface holds more than two placeholders')
        input = Math.max(700, input - decision.ranges.reduce((sum, r) => sum + r.tokens, 0))
      } else if (decision.kind === 'stuck') {
        stucks += 1
        // Stuck is only allowed when no whole, movable cycle sits right at the start of either segment.
        const guardedIndex = entering.length > 0 ? ledger.cycles.length - 1 : ledger.cycles.findLast(c => c.seqs.some(seq => l.events[seq].type === 'user/message' && l.events[seq].data.source.kind === 'user'))?.index ?? ledger.cycles.length - 1
        const firstFront = ledger.cycles.find(c => !c.swapped && c.index < guardedIndex)
        if (firstFront !== undefined && !firstFront.holdsFixedNode) {
          const at = surface.indexOf(firstFront.seqs[0])
          const precededByFixed = surface.slice(0, at).some(seq => l.events[seq].type === 'developer/message')
          if (!precededByFixed) fail('stuck although the oldest front cycle is movable')
        }
        break
      }
      if (pendingHuman !== null) { l.user(pendingHuman.content[0].text); pendingHuman = null }
      l.header()
      input += 100 + random(900)
      const kind = random(10)
      if (kind < 6) { id += 1; l.cycle(input, `k${id}`) }
      else if (kind < 8) { l.assistant(input); l.user('steer', 'watt-code-steer') }
      else if (kind === 8) { l.assistant(input); pendingHuman = HUMAN(`t${step}`) }
      else { l.assistant(input); if (random(3) === 0) l.developer() }
    }
  }
  out.property = { problems: problems.slice(0, 3), swaps, stucks, decisions, keptCycles }
}
console.log(JSON.stringify(out))
"""

PLACEHOLDER = "[context swapped out: cycles {:06d}-{:06d} ({:06d} cycles) are no longer in your context; the original messages are kept in the session log]"


def placeholder(first: int, last: int) -> str:
    return PLACEHOLDER.format(first, last, last - first + 1)


@unittest.skipUnless(
    (DIST / "swap-plan.js").is_file() and (DIST / "swap.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class F5Ac2PlanUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            ["node", "--input-type=module", "-e", SCRIPT, str(DIST), str(HELPER)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.r = json.loads(completed.stdout)

    def test_nothing_happens_below_the_high_watermark_or_without_numbers(self):
        self.assertEqual(self.r["belowHigh"], "none")
        self.assertEqual(self.r["noWindow"], "none")
        self.assertEqual(self.r["noUsage"], "none")

    def test_the_cycle_of_the_current_human_message_stays(self):
        decision = self.r["backOnly"]
        cycles = self.r["backOnlyCycles"]
        self.assertEqual(decision["kind"], "swap")
        self.assertEqual(len(decision["ranges"]), 1)
        only = decision["ranges"][0]
        # Need 4,000: cycles 1-4 (1,000 each); cycle 0 (the human message) and the open cycle 5 stay.
        self.assertEqual((only["firstCycle"], only["lastCycle"]), (1, 4))
        self.assertEqual(only["tokens"], 4000)
        self.assertEqual(
            only["shadowedSeqs"], [seq for c in cycles[1:5] for seq in c["seqs"]]
        )
        self.assertEqual(
            (only["startSeq"], only["endSeq"]),
            (cycles[1]["seqs"][0], cycles[4]["seqs"][-1]),
        )
        self.assertTrue(self.r["keepOneLeavesOpen"])

    def test_it_stops_as_soon_as_the_low_watermark_is_reached(self):
        only = self.r["needOne"]["ranges"][0]
        self.assertEqual(
            (only["firstCycle"], only["lastCycle"], only["tokens"]), (1, 1, 1000)
        )

    def test_keep_cycles_counts_cycles(self):
        only = self.r["keepTwo"]["ranges"][0]
        self.assertEqual((only["firstCycle"], only["lastCycle"]), (1, 3))
        only = self.r["keepFour"]["ranges"][0]
        self.assertEqual((only["firstCycle"], only["lastCycle"]), (1, 1))
        self.assertEqual(self.r["stuck"], "stuck")
        big = self.r["keepThreeBigOpen"]
        # Six cycles; the open one has 11 members and still counts as one.
        self.assertEqual(big["sizes"], [1, 2, 2, 2, 2, 11])
        only = big["decision"]["ranges"][0]
        self.assertEqual((only["firstCycle"], only["lastCycle"]), (1, 2))
        counted = self.r["keepCountsUnswapped"]
        self.assertEqual(counted["swapped"], [1, 2])
        only = counted["decision"]["ranges"][0]
        # The old block (cycles 1-2) grows by cycles 3 and 4; 5, 6 and the open 7 stay.
        self.assertEqual((only["firstCycle"], only["lastCycle"]), (1, 4))
        self.assertEqual(only["tokens"], 2000)

    def test_extension_and_merging_across_turns(self):
        t = self.r["turns"]
        head = ["system/message", "task"]
        tail2 = ["assistant/message", "tool/result"]
        self.assertEqual(t["first"], head + [placeholder(1, 1)] + tail2 * 4)
        self.assertEqual(t["noSecondSwapWithoutUsage"], "none")
        # Input 6,500, low 5,000: need 1,500, so cycles 2 and 3 join the same block; still one placeholder.
        self.assertEqual(t["extended"][:3], head + [placeholder(1, 3)])
        self.assertEqual(sum(1 for x in t["extended"] if x.startswith("[context")), 1)
        self.assertEqual(t["pruneTokens"][:2], [1000, 2000])
        # Turn 2: the front range starts at cycle 0's first member and covers the old back block.
        plan = t["turn2Plan"]
        self.assertEqual(len(plan["ranges"]), 1)
        self.assertEqual(plan["ranges"][0]["startSeq"], t["cycleZeroSeqs"][0])
        self.assertEqual(plan["ranges"][0]["firstCycle"], 0)
        self.assertEqual(t["turn2"][0], "system/message")
        self.assertTrue(
            t["turn2"][1].startswith("[context swapped out: cycles 000000-")
        )
        self.assertEqual(sum(1 for x in t["turn2"] if x.startswith("[context")), 1)
        # Later in turn 2 a back block appears next to the front one.
        self.assertEqual(sum(1 for x in t["turn2Back"] if x.startswith("[context")), 2)
        # Turn 3: the front range covers turn 2's back block.
        self.assertEqual(sum(1 for x in t["turn3"] if x.startswith("[context")), 1)
        self.assertTrue(
            t["turn3"][1].startswith("[context swapped out: cycles 000000-")
        )

    def test_placeholders_are_the_fixed_template(self):
        p = self.r["placeholder"]
        self.assertEqual(p["a"], placeholder(12, 47))
        self.assertEqual(p["b"], placeholder(0, 0))
        self.assertEqual(p["c"], placeholder(999998, 999999))
        self.assertEqual(len(set(p["lengths"])), 1)
        # Invariant 1: every placeholder the host wrote matches the template character for character.
        written = self.r["turns"]["placeholders"]
        self.assertGreaterEqual(len(written), 5)
        pattern = r"^\[context swapped out: cycles \d{6}-\d{6} \(\d{6} cycles\) are no longer in your context; the original messages are kept in the session log\]$"
        for item in written:
            self.assertRegex(item["text"], pattern)
            self.assertEqual(item["length"], len(placeholder(0, 0)))
            # The human-facing summary rides in source.summary, never in the model's text.
            self.assertRegex(
                item["summary"],
                r"^Input [\d,]+ tokens reached the high watermark [\d,]+; swapped out cycle \d",
            )
            self.assertNotIn("Input", item["text"])
            self.assertEqual(item["form"], "notice")

    def test_a_fixed_node_truncates_the_segment(self):
        self.assertEqual(self.r["fixedNode"], "stuck")
        self.assertEqual(
            self.r["stuckThrow"], {"isStuck": True, "exact": True, "appended": 0}
        )
        between = self.r["fixedBetween"]
        only = between["decision"]["ranges"][0]
        self.assertEqual((only["firstCycle"], only["lastCycle"]), (1, 1))
        self.assertEqual(only["shadowedSeqs"], between["first"])

    def test_check_ranges_refuses_every_bad_range(self):
        refused = self.r["refused"]
        self.assertEqual(refused["good"], "accepted")
        expected = {
            "currentHuman": "covers the current human message's cycle",
            "splitPair": "splits a tool call from its result",
            "splitPairResult": "splits a tool call from its result",
            "newest": "covers the newest cycle",
            "system": "covers a system/message",
            "wrongSeqs": "shadowedSeqs do not match the span",
            "overlap": "ranges overlap",
            "notOnSurface": "not a surface span",
            "thirdPlaceholder": "would leave more than two placeholders",
        }
        for name, reason in expected.items():
            self.assertIn(reason, refused[name], name)

    def test_the_window_is_the_selected_models(self):
        w = self.r["window"]
        # 6,000 of input: under 60% of 100,000, over 60% of 10,000 (the log says the opposite in each case).
        self.assertEqual(w["bigger"], 0)
        self.assertEqual(w["smaller"], 2)
        self.assertTrue(
            w["smallerText"].startswith("[context swapped out: cycles 000001-")
        )
        self.assertEqual(w["unknown"], 0)

    def test_a_reused_tool_call_id_pairs_with_its_own_result(self):
        reused = self.r["reusedId"]
        self.assertNotIn("error", reused)
        self.assertEqual(reused["appended"], 2)
        self.assertTrue(reused["surface"][2].startswith("[context swapped out"))
        # Half of one pair is still refused.
        self.assertIn("splits a tool call from its result", self.r["reusedIdSplit"])

    def test_a_fixed_message_inside_the_protected_cycle_does_not_hide_the_back(self):
        s = self.r["splitProtected"]
        # Cycle 0 (protected) holds the developer message; cycles 1 and 2 free 2,500 each; need 2,500.
        self.assertEqual(s["cycles"][0][2], True)
        self.assertEqual([c[1] for c in s["cycles"][1:3]], [2500, 2500])
        self.assertEqual(s["decision"]["kind"], "swap")
        only = s["decision"]["ranges"][0]
        self.assertEqual(
            (only["firstCycle"], only["lastCycle"], only["tokens"]), (1, 1, 2500)
        )
        self.assertEqual(only["shadowedSeqs"], s["first"])

    def test_property_every_decision_respects_the_rules(self):
        prop = self.r["property"]
        self.assertEqual(prop["problems"], [])
        self.assertGreater(prop["swaps"], 200)
        self.assertGreater(prop["decisions"], 2000)
        self.assertGreater(prop["keptCycles"], 200)

    def test_settings_parser(self):
        self.assertEqual(
            self.r["defaults"],
            {"v": 2, "highPercent": 60, "lowPercent": 20, "keepCycles": 5},
        )
        s = self.r["settings"]
        self.assertEqual(
            s["ok"], {"v": 2, "highPercent": 12.5, "lowPercent": 5, "keepCycles": 3}
        )
        self.assertEqual(s["edges"], 2)
        for name, rejected in s["rejected"].items():
            self.assertTrue(rejected, name)


if __name__ == "__main__":
    unittest.main()
