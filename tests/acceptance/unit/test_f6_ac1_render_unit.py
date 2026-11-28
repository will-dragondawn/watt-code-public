"""F6 AC-1 unit: the swapped-out file text is decided by the session log alone.

Literal event sequences go through the built ``renderSwappedOut`` under Node;
each rule of AC-1 (which cycles appear, the header lines, each block type, no
truncation, determinism) is asserted on the exact text.
"""

import json
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
HELPER = Path(__file__).resolve().parent / "helpers" / "f5_log.mjs"

CODE = "r = sh(r'''rg -n \"def fetch\" src''')\nshow_to_llm(r.stdout, size=800)"

SCRIPT = r"""
import { pathToFileURL } from 'node:url'
const { renderSwappedOut, swappedOutHeader, SWAPPED_OUT_FILE } = await import(pathToFileURL(process.argv[1]).href)
const { placeholderText } = await import(pathToFileURL(process.argv[2]).href)
const { foldLedger } = await import(pathToFileURL(process.argv[3]).href)
const { log } = await import(pathToFileURL(process.argv[4]).href)
const CODE = process.argv[5]
const out = { file: SWAPPED_OUT_FILE, header412: swappedOutHeader(412), placeholder: placeholderText(0, 2) }

{ // No swap by this plugin.
  const l = log(); l.system(); l.user('task'); l.header(); l.cycle(1000, 'a'); l.cycle(1200, 'b')
  out.noSwap = renderSwappedOut(l.events) === undefined
  // A foreign replacement is not this plugin's swap.
  const f = log(); f.system(); const u = f.user('task'); f.header(); f.assistant(1000); f.assistant(1100)
  f.prune([u], 5); f.placeholder([u], 'compact-checkpoint')
  out.foreignSwap = renderSwappedOut(f.events) === undefined
}
{
  const l = log()
  const push = (type, data) => { l.events.push({ type, seq: l.events.length, time: 0, data, surfaceOp: 'append' }); return l.events.length - 1 }
  const assistant = (input, content) => push('assistant/message', { turn: 1, step: 1, message: { role: 'assistant', content }, stream: [], usage: { inputTokens: input, outputTokens: 1 } })
  const result = (id, text, isError) => push('tool/result', { turn: 1, step: 1, message: { role: 'tool', toolCallId: id, content: [{ type: 'text', text }], ...(isError ? { isError: true } : {}) } })
  const big = 'B'.repeat(300 * 1024)
  l.system(); l.header()
  const moved = []
  // cycle 0
  moved.push(l.user('Fix the timeout bug in fetch(). Do not touch tests/legacy/.'))
  // cycle 1
  moved.push(assistant(1000, [
    { type: 'reasoning', text: 'The bug report mentions fetch(); find it first.' },
    { type: 'text', text: "I'll look at the fetch function first." },
    { type: 'tool-call', id: 'a', name: 'execute_code', arguments: JSON.stringify({ code: CODE }) },
  ]))
  moved.push(result('a', 'src/net.py:41:def fetch(url, timeout=None):\n'))
  // cycle 2
  moved.push(assistant(1500, [
    { type: 'tool-call', id: 'b', name: 'wait', arguments: JSON.stringify({ reason: 'waiting for the test run' }) },
    { type: 'tool-call', id: 'c', name: 'two', arguments: '{"a":"x","b":"y"}' },
    { type: 'tool-call', id: 'd', name: 'broken', arguments: '{not json' },
    { type: 'tool-call', id: 'e', name: 'number', arguments: '{"n":1}' },
    { type: 'image', url: 'x' },
    { type: 'text', text: '' },
  ]))
  moved.push(result('b', 'No background job is running.', true))
  moved.push(l.user('Continue using execute_code.', 'watt-code-steer'))
  moved.push(result('c', big))
  // cycle 3 and 4 stay in context
  assistant(2000, [{ type: 'text', text: 'KEPT-ONE' }])
  assistant(2500, [{ type: 'text', text: 'KEPT-LATEST' }])
  const prune = l.prune(moved, 1500)
  l.placeholder(moved)
  const ledger = foldLedger(l.events)
  const text = renderSwappedOut(l.events)
  out.main = {
    text: text.replace(big, '<BIG>'),
    hasBig: text.includes(big),
    lastSwapSeq: ledger.lastSwapSeq,
    prune,
    swapped: ledger.cycles.filter(c => c.swapped).map(c => c.index),
    twice: text === renderSwappedOut(l.events),
  }
  // A second swap moves cycle 3 too: the header follows the newer prune.
  const second = l.events.length
  l.prune([moved.at(-1) + 1], 500)
  l.placeholder([moved.at(-1) + 1])
  const later = renderSwappedOut(l.events)
  out.second = { firstLine: later.split('\n')[0], prune: second, hasKeptOne: later.includes('KEPT-ONE'), hasLatest: later.includes('KEPT-LATEST'), titles: later.split('\n').filter(line => line.startsWith('=====')) }
}
{ // A message whose content is not an array: the header line only.
  const l = log(); l.system(); l.header()
  l.events.push({ type: 'user/message', seq: l.events.length, time: 0, data: { id: 'u', role: 'user', content: 'plain', source: { kind: 'user' } }, surfaceOp: 'append' })
  const u = l.events.length - 1
  l.assistant(1000); l.assistant(1100)
  l.swap([u], 10)
  out.notArray = renderSwappedOut(l.events).split('\n').slice(1)
}
console.log(JSON.stringify(out))
"""

EXPECTED = f"""swapped-out messages through event {{prune}}
===== cycle 000000 =====
--- user ---
Fix the timeout bug in fetch(). Do not touch tests/legacy/.
===== cycle 000001 =====
--- assistant ---
[reasoning]
The bug report mentions fetch(); find it first.
I'll look at the fetch function first.
[call execute_code]
{CODE}
--- tool ---
src/net.py:41:def fetch(url, timeout=None):
===== cycle 000002 =====
--- assistant ---
[call wait]
waiting for the test run
[call two]
{{{{"a":"x","b":"y"}}}}
[call broken]
{{{{not json
[call number]
{{{{"n":1}}}}
[image]
--- tool (error) ---
No background job is running.
--- user (watt-code-steer) ---
Continue using execute_code.
--- tool ---
<BIG>
"""


@unittest.skipUnless(
    (DIST / "swapped-out.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class F6Ac1RenderUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                str(DIST / "swapped-out.js"),
                str(DIST / "swap.js"),
                str(DIST / "swap-ledger.js"),
                str(HELPER),
                CODE,
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.r = json.loads(completed.stdout)

    def test_a_log_without_a_swap_by_this_plugin_renders_nothing(self):
        self.assertTrue(self.r["noSwap"])
        self.assertTrue(self.r["foreignSwap"])

    def test_the_header_names_the_latest_swap_event(self):
        self.assertEqual(self.r["header412"], "swapped-out messages through event 412")
        main = self.r["main"]
        self.assertEqual(main["lastSwapSeq"], main["prune"])
        self.assertEqual(
            main["text"].split("\n")[0],
            f"swapped-out messages through event {main['prune']}",
        )

    def test_the_whole_text_is_exact(self):
        main = self.r["main"]
        self.assertEqual(
            main["text"], EXPECTED.format(prune=main["prune"]).replace("{{", "{")
        )

    def test_only_swapped_cycles_appear_and_no_placeholder_text(self):
        main = self.r["main"]
        self.assertEqual(main["swapped"], [0, 1, 2])
        self.assertNotIn("KEPT-ONE", main["text"])
        self.assertNotIn("KEPT-LATEST", main["text"])
        self.assertNotIn("[placeholder]", main["text"])
        self.assertNotIn("context swapped out", main["text"])

    def test_cycle_titles_use_the_placeholders_digits(self):
        # placeholderText(0, 2) names cycles 000000-000002.
        self.assertIn("cycles 000000-000002", self.r["placeholder"])
        for number in ("000000", "000001", "000002"):
            self.assertIn(f"===== cycle {number} =====\n", self.r["main"]["text"])

    def test_execute_code_is_written_as_the_code_itself(self):
        text = self.r["main"]["text"]
        self.assertIn(f"[call execute_code]\n{CODE}\n", text)
        self.assertNotIn("\\n", text.replace("<BIG>", ""))
        self.assertNotIn('\\"', text)

    def test_a_300_kb_result_is_whole(self):
        self.assertTrue(self.r["main"]["hasBig"])

    def test_the_same_log_renders_the_same_text(self):
        self.assertTrue(self.r["main"]["twice"])

    def test_a_later_swap_moves_the_header_and_adds_its_cycle(self):
        second = self.r["second"]
        self.assertEqual(
            second["firstLine"], f"swapped-out messages through event {second['prune']}"
        )
        self.assertTrue(second["hasKeptOne"])
        self.assertFalse(second["hasLatest"])
        self.assertEqual(
            second["titles"],
            [f"===== cycle 00000{index} =====" for index in range(4)],
        )

    def test_content_that_is_not_an_array_writes_the_header_line_only(self):
        self.assertEqual(
            self.r["notArray"], ["===== cycle 000000 =====", "--- user ---", ""]
        )

    def test_the_file_name(self):
        self.assertEqual(self.r["file"], "swapped-out.txt")
