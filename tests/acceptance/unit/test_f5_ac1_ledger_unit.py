"""F5 AC-1 unit: the swap ledger is folded from the session log alone.

Literal event sequences go through the built ``foldLedger`` under Node; each
case of AC-1 (normal difference, the cycle still open at a swap, negative
difference, cycle 0, header change, interrupted reply, cache redistribution,
system-inserted user messages) is asserted on its numbers.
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
const { foldLedger, totalInput, releasable } = await import(pathToFileURL(process.argv[1]).href)
const { log } = await import(pathToFileURL(process.argv[2]).href)
const brief = ledger => ({ ...ledger, cycles: ledger.cycles.map(c => ({ ...c, releasable: releasable(c) })) })
const OK = input => ({ v: 1, status: 'ok', input, usage: { inputTokens: input }, provider: 'p', model: 'm', latencyMs: 5 })
const out = {}

// Probe 1,000; boundaries 3,500 / 6,000 / 8,500 / 10,000 / 10,800; cycles 0-2 (7,500) swapped; next 4,000.
function chain({ probe, lateProbe = false, swapTokens = 7500 }) {
  const l = log()
  l.system(); const u = l.user('task'); l.header(); l.context(100000)
  if (probe !== undefined && !lateProbe) l.probe(probe)
  const c1 = l.cycle(3500, 'a'); const c2 = l.cycle(6000, 'b'); l.cycle(8500, 'c'); l.cycle(10000, 'd'); l.cycle(10800, 'e')
  const before = foldLedger(l.events)
  l.swap([u, ...c1, ...c2], swapTokens)
  if (probe !== undefined && lateProbe) l.probe(probe)
  l.header()
  l.cycle(4000, 'f')
  return { before: brief(before), after: brief(foldLedger(l.events)), twice: JSON.stringify(foldLedger(l.events)) === JSON.stringify(foldLedger(l.events)) }
}
out.measured = chain({ probe: OK(1000) })
out.unknownMoved = chain({ probe: undefined })
out.failedProbe = chain({ probe: { v: 1, status: 'failed', reason: 'timeout', latencyMs: 10000 } })
out.lateProbe = chain({ probe: OK(1000), lateProbe: true })

{ // Probe 6,000 and a first reply of 9,000; then 10,000 -> 10,800.
  const l = log(); l.system(); l.user('task'); l.header(); l.probe(OK(6000)); l.assistant(9000); l.assistant(10000); l.assistant(10800); l.assistant(10900)
  out.cycleZero = brief(foldLedger(l.events))
}
{ // A base larger than the first reply.
  const l = log(); l.system(); l.user('task'); l.header(); l.probe(OK(9500)); l.assistant(9000); l.assistant(9100)
  out.cycleZeroNegative = brief(foldLedger(l.events))
}
{ // Negative difference without a swap.
  const l = log(); l.system(); l.user('task'); l.header(); l.probe(OK(100)); l.assistant(5000); l.assistant(4000); l.assistant(4500)
  out.negative = brief(foldLedger(l.events))
}
{ // Model change, then a system prompt rewrite, then an unchanged header.
  const l = log(); const s = l.system(); l.user('task'); l.header('m'); l.probe(OK(100)); l.assistant(1000)
  l.header('m2'); l.assistant(1500)
  l.systemReplace(s, 'SYS2'); l.header('m2'); l.assistant(2100)
  l.header('m2'); l.assistant(2600); l.assistant(2700)
  out.headerChange = brief(foldLedger(l.events))
}
{ // The header changed before the first reply: cycle 0 is not comparable with the probe.
  const l = log(); l.system(); l.user('task'); l.header('m'); l.probe(OK(100)); l.header('m2'); l.assistant(1000); l.assistant(1100)
  out.headerChangeBeforeFirst = brief(foldLedger(l.events))
}
{ // An interrupted reply without usage draws no boundary.
  const l = log(); l.system(); l.user('task'); l.header(); l.probe(OK(100)); l.assistant(1000); l.assistant(null, { interrupted: true }); l.user('again'); l.assistant(1300); l.assistant(1400)
  out.interrupted = brief(foldLedger(l.events))
}
{ // inputTokens shrinks while cacheReadTokens grows by the same amount.
  const l = log(); l.system(); l.user('task'); l.header(); l.probe(OK(100)); l.assistant(1000); l.assistant(200, { cacheRead: 800 }); l.assistant(150, { cacheRead: 700, cacheWrite: 250 })
  out.cache = brief(foldLedger(l.events))
}
{ // Steer, notice and runtime-context user messages stay inside their cycle.
  const plain = log(); plain.system(); plain.user('task'); plain.header(); plain.assistant(1000); plain.assistant(1200); plain.assistant(1300)
  const l = log(); l.system(); l.user('task'); l.user('ctx', 'runtime-context'); l.header(); l.assistant(1000); l.user('continue', 'watt-code-steer'); l.user('job', 'watt-code-job-notice-v1'); l.assistant(1200); l.assistant(1300)
  out.inserted = { plain: foldLedger(plain.events).cycles.length, withInserted: foldLedger(l.events).cycles.length, members: foldLedger(l.events).cycles.map(c => c.seqs.length) }
}
{ // Surface facts: swapped, a fixed node inside a cycle, a foreign replacement, no usage at all.
  const l = log(); l.system(); const u = l.user('task'); l.header(); l.context(); const a = l.assistant(1000); l.developer(); l.user('next', 'watt-code-steer'); l.assistant(1500); l.assistant(1600)
  l.prune([u], 5); l.placeholder([u], 'compact-checkpoint')
  out.surface = brief(foldLedger(l.events))
  const empty = log(); empty.system(); empty.user('task')
  out.empty = brief(foldLedger(empty.events))
  void a
}
out.totalInput = [totalInput({ inputTokens: 5 }), totalInput({ inputTokens: 5, cacheReadTokens: 7 }), totalInput({ inputTokens: 5, cacheReadTokens: 7, cacheWriteTokens: 11 })]
console.log(JSON.stringify(out))
"""


def cycles(ledger, field):
    return [cycle[field] for cycle in ledger["cycles"]]


@unittest.skipUnless(
    (DIST / "swap-ledger.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class F5Ac1LedgerUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                str(DIST / "swap-ledger.js"),
                str(HELPER),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.r = json.loads(completed.stdout)

    def test_total_input_sums_the_three_parts(self):
        self.assertEqual(self.r["totalInput"], [5, 12, 23])

    def test_differences_are_the_cycle_costs(self):
        before = self.r["measured"]["before"]
        self.assertEqual(cycles(before, "tokens"), [2500, 2500, 2500, 1500, 800, 0])
        self.assertEqual(
            cycles(before, "state"),
            ["measured", "measured", "measured", "measured", "measured", "open"],
        )
        self.assertEqual((before["lastInput"], before["baseInput"]), (10800, 1000))
        self.assertEqual(before["contextWindow"], 100000)
        self.assertIsNone(before["lastSwapSeq"])

    def test_the_cycle_open_at_a_swap_is_solved_from_the_two_real_inputs(self):
        after = self.r["measured"]["after"]
        # 4,000 - 10,800 + 7,500 = 700 for the cycle that was open at the swap.
        self.assertEqual(cycles(after, "tokens"), [2500, 2500, 2500, 1500, 800, 700, 0])
        self.assertEqual(after["cycles"][5]["state"], "measured")
        self.assertEqual(
            cycles(after, "swapped"), [True, True, True, False, False, False, False]
        )
        self.assertEqual(after["lastInput"], 4000)
        self.assertGreater(after["lastInputSeq"], after["lastSwapSeq"])

    def test_a_swap_that_moved_an_unknown_cycle_leaves_the_open_cycle_unknown(self):
        for name in ("unknownMoved", "failedProbe"):
            with self.subTest(name):
                after = self.r[name]["after"]
                self.assertEqual(after["cycles"][0]["state"], "unknown")
                self.assertEqual(after["cycles"][0]["releasable"], 0)
                self.assertIsNone(after["baseInput"])
                # Not the 700 the formula would give.
                self.assertEqual(
                    (after["cycles"][5]["state"], after["cycles"][5]["tokens"]),
                    ("unknown", 0),
                )

    def test_a_probe_record_later_than_the_prune_does_not_count_for_that_prune(self):
        after = self.r["lateProbe"]["after"]
        self.assertEqual(
            (after["cycles"][0]["state"], after["cycles"][0]["tokens"]),
            ("measured", 2500),
        )
        self.assertEqual(
            (after["cycles"][5]["state"], after["cycles"][5]["tokens"]), ("unknown", 0)
        )

    def test_cycle_zero_is_the_first_reply_minus_the_base_probe(self):
        ledger = self.r["cycleZero"]
        self.assertEqual(
            (ledger["cycles"][0]["state"], ledger["cycles"][0]["tokens"]),
            ("measured", 3000),
        )
        self.assertEqual(cycles(ledger, "tokens"), [3000, 1000, 800, 100, 0])
        negative = self.r["cycleZeroNegative"]
        self.assertEqual(
            (negative["cycles"][0]["state"], negative["cycles"][0]["tokens"]),
            ("anomaly", 0),
        )

    def test_a_negative_difference_is_zero_and_an_anomaly(self):
        ledger = self.r["negative"]
        self.assertEqual(
            (ledger["cycles"][1]["state"], ledger["cycles"][1]["tokens"]),
            ("anomaly", 0),
        )
        self.assertEqual(ledger["cycles"][1]["releasable"], 0)
        self.assertEqual(ledger["cycles"][2]["state"], "measured")

    def test_a_header_change_makes_the_cycle_unknown(self):
        ledger = self.r["headerChange"]
        # Model change, system rewrite, then an unchanged header.
        self.assertEqual(
            cycles(ledger, "state"),
            ["measured", "unknown", "unknown", "measured", "measured", "open"],
        )
        self.assertEqual(cycles(ledger, "tokens"), [900, 0, 0, 500, 100, 0])
        self.assertEqual(
            self.r["headerChangeBeforeFirst"]["cycles"][0]["state"], "unknown"
        )

    def test_an_interrupted_reply_without_usage_draws_no_boundary(self):
        ledger = self.r["interrupted"]
        self.assertEqual(len(ledger["cycles"]), 4)
        # The interrupted reply and the next user message join the cycle before them.
        self.assertEqual(len(ledger["cycles"][1]["seqs"]), 3)
        self.assertEqual(
            (ledger["cycles"][1]["state"], ledger["cycles"][1]["tokens"]),
            ("measured", 300),
        )

    def test_cache_redistribution_is_a_zero_difference(self):
        ledger = self.r["cache"]
        self.assertEqual(cycles(ledger, "tokens"), [900, 0, 100, 0])
        self.assertEqual(
            cycles(ledger, "state"), ["measured", "measured", "measured", "open"]
        )

    def test_system_inserted_user_messages_do_not_add_cycles(self):
        inserted = self.r["inserted"]
        self.assertEqual(inserted["plain"], inserted["withInserted"])
        self.assertEqual(inserted["members"], [2, 3, 1, 1])

    def test_surface_facts(self):
        ledger = self.r["surface"]
        # Cycle 1 has a developer/message between its reply and its steer message.
        self.assertEqual(cycles(ledger, "holdsFixedNode"), [False, True, False, False])
        # A replacement that is not this plugin's is not a swap of ours.
        self.assertIsNone(ledger["lastSwapSeq"])
        self.assertIsNone(ledger["contextWindow"])
        empty = self.r["empty"]
        self.assertEqual(cycles(empty, "state"), ["open"])
        self.assertEqual((empty["lastInput"], empty["lastInputSeq"]), (None, None))

    def test_folding_twice_gives_the_same_ledger(self):
        for name in ("measured", "unknownMoved", "failedProbe", "lateProbe"):
            self.assertTrue(self.r[name]["twice"], name)


if __name__ == "__main__":
    unittest.main()
