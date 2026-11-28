"""F5 AC-5 unit: the swap-out notice Definition.

It claims only this plugin's replacement user/message events, folds the
placeholders of one swap into one node anchored at the first, and shows the
summary the host wrote with the swap: what triggered it and which cycles left
on the first line, how much below. swapSummary's wording is the spec's.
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
const m = await import(pathToFileURL(process.argv[1] + '/swap-definition.js').href)
const { swapSummary } = await import(pathToFileURL(process.argv[1] + '/swap.js').href)
const d = m.swapDefinition
const replace = { op: 'replace', startSeq: 3, endSeq: 9 }
const event = (id, kind, surfaceOp = replace, type = 'user/message') => ({ type, seq: 20, surfaceOp, data: { id, role: 'user', content: [{ type: 'text', text: '[context swapped out: cycles 000001-000003 (000003 cycles) ...]' }], source: { kind, form: 'notice', summary: swapSummary(9004, 8388.608, [1, 2, 3], 3690) } } })
const first = event('watt-code-swap-33:0', 'watt-code-swap')
const location = { kind: 'turn' }
const node = d.buildViewNode({ key: 'k', id: 'watt-code-swap-33', state: null, start: { event: first, location } })
console.log(JSON.stringify({
  kind: d.kind, target: d.target,
  summaries: { one: swapSummary(3060, 3040.87, [3], 358), two: swapSummary(3060, 3040.87, [0, 1, 3], 848), gaps: swapSummary(6200, 6000, [0, 4, 5, 9], 5200), run: swapSummary(9004, 8388.608, [1, 2, 3], 3690) },
  match: {
    first: d.match(first),
    second: d.match(event('watt-code-swap-33:1', 'watt-code-swap')),
    otherSwap: d.match(event('watt-code-swap-57:0', 'watt-code-swap')),
    appended: d.match(event('x:0', 'watt-code-swap', 'append')),
    human: d.match(event('u1', 'user', 'append')),
    compaction: d.match(event('c1', 'compact-checkpoint')),
    steer: d.match(event('s1', 'watt-code-steer', 'append')),
    prune: d.match({ type: 'compaction/prune', seq: 19, data: { shadowedSeqs: [3] } }),
  },
  node,
  noStart: d.buildViewNode({ key: 'k', id: 'x', state: null }),
  nodeText: JSON.stringify(node),
}))
"""


@unittest.skipUnless(
    (DIST / "swap-definition.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class F5Ac5NoticeUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                str(DIST),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.r = json.loads(completed.stdout)

    def test_the_summary_says_what_triggered_the_swap_and_what_left(self):
        self.assertEqual((self.r["kind"], self.r["target"]), ("watt-code-swap", "chat"))
        tail = "The original content is still saved in full in the session log; the conversation shown here is not affected."
        s = self.r["summaries"]
        self.assertEqual(
            s["run"],
            "Input 9,004 tokens reached the high watermark 8,389; swapped out cycle 1–3\n"
            "This swap moved 3 cycles, 3,690 tokens in total. " + tail,
        )
        self.assertEqual(
            s["one"],
            "Input 3,060 tokens reached the high watermark 3,041; swapped out cycle 3\n"
            "This swap moved 1 cycle, 358 tokens in total. " + tail,
        )
        self.assertEqual(
            s["two"].split("\n")[0],
            "Input 3,060 tokens reached the high watermark 3,041; swapped out cycle 0–1 and cycle 3",
        )
        self.assertEqual(
            s["gaps"].split("\n")[0],
            "Input 6,200 tokens reached the high watermark 6,000; swapped out cycle 0, cycle 4–5 and cycle 9",
        )

    def test_one_swap_is_one_node(self):
        m = self.r["match"]
        self.assertEqual(
            m["first"], {"id": "watt-code-swap-33", "role": "start", "exclusive": True}
        )
        self.assertEqual(
            m["second"],
            {"id": "watt-code-swap-33", "role": "update", "exclusive": True},
        )
        self.assertEqual(m["otherSwap"]["id"], "watt-code-swap-57")

    def test_only_this_plugins_replacements_are_claimed(self):
        m = self.r["match"]
        for name in ("appended", "human", "compaction", "steer", "prune"):
            self.assertIsNone(m[name], name)

    def test_the_node_sits_at_the_swap_and_shows_the_summary(self):
        node = self.r["node"]
        self.assertEqual(node["anchorSeq"], 20)
        self.assertEqual(node["location"], {"kind": "turn"})
        self.assertEqual(
            (node["kind"], node["visibility"]), ("watt-code-swap", "visible")
        )
        self.assertEqual(
            node["data"],
            {
                "title": "Input 9,004 tokens reached the high watermark 8,389; swapped out cycle 1–3",
                "body": "This swap moved 3 cycles, 3,690 tokens in total. The original content is still saved in full in the session log; the conversation shown here is not affected.",
            },
        )
        # The model-facing placeholder text never reaches the node.
        self.assertNotIn("context swapped out", self.r["nodeText"])
        self.assertIsNone(self.r["noStart"])


if __name__ == "__main__":
    unittest.main()
