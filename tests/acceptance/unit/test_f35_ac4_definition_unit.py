"""F3.5 AC-4/AC-5 unit: the turn-level Definition and the host's presentation meta.

The built modules are imported directly under Node (no React, no DOM, no
DSH). The Definition is driven through match/start/update/buildViewNode with
hand-written events and contexts; the host's tools are read from a fake ctx.
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"

SCRIPT = r"""
const [definitionModule, preset] = await Promise.all([import(process.argv[1]), import(process.argv[2])])
const { finalDefinition: d } = definitionModule
const call = (name, args, extra = {}) => ({ type: 'tool/call', seq: 5, data: { turn: 1, step: 2, callId: 'c1', name, arguments: typeof args === 'string' ? args : JSON.stringify(args), ...extra } })
const result = (meta, surfaceOp = 'append') => ({ type: 'tool/result', seq: 6, surfaceOp, data: { turn: 1, step: 2, message: { source: { kind: 'tool', callId: 'c1' } }, ...(meta === undefined ? {} : { meta }) } })
const match = {
  complete: d.match(call('complete', { content: 'done' })),
  giveUp: d.match(call('give_up', { preamble: 'blocked' })),
  invalidArgs: d.match(call('complete', { text: 'x' })),
  notJson: d.match(call('give_up', '{oops')),
  otherTool: d.match(call('execute_code', { code: 'x' })),
  wait: d.match(call('wait', { waiting_for: 'x' })),
  resultComplete: d.match(result({ wattCodeFinal: 'complete' })),
  resultGiveUp: d.match(result({ wattCodeFinal: 'give_up' })),
  resultNoMeta: d.match(result(undefined)),
  resultOtherMeta: d.match(result({ wattCodeFinal: 'wait' })),
  resultMetaArray: d.match(result(['wattCodeFinal'])),
  resultNotAppend: d.match(result({ wattCodeFinal: 'complete' }, 'replace')),
  liveChunk: d.match({ type: 'assistant/live-chunk', seq: 4, data: { turn: 1, step: 2, chunk: { type: 'tool-call-delta', index: 0, id: 'c1', name: 'complete', argumentsDelta: '{"content":"do' } } }),
  userMessage: d.match({ type: 'user/message', seq: 3, data: { id: 'u', source: { kind: 'user' } } }),
}
const startEvent = call('complete', { content: '**done**' })
const location = status => ({ kind: 'step', step: { status } })
const ctx = (state, status) => ({ key: 'k', id: 'c1', state, ...(state === undefined ? {} : { start: { event: startEvent, location: location(status) } }) })
const started = d.start(ctx(undefined), { event: startEvent })
const afterResult = d.update({ ...ctx(started, 'open'), state: started }, { event: result({ wattCodeFinal: 'complete' }) })
const node = {
  noState: d.buildViewNode({ key: 'k', id: 'c1', state: undefined }),
  open: d.buildViewNode(ctx(started, 'open')),
  stepClosed: d.buildViewNode(ctx(started, 'closed')),
  resultArrived: d.buildViewNode(ctx(afterResult, 'open')),
}
let startInvalid
try { d.start(ctx(undefined), { event: call('complete', { text: 'x' }) }); startInvalid = 'accepted' } catch (error) { startInvalid = 'refused' }
const tools = []
preset.apply({
  tools: { register(definition) { tools.push(definition) }, restrict() {} },
  systemPrompt: new Proxy({}, { get: () => () => () => {} }),
  wattCodeRuntime: {},
  on() {},
  effect() {},
}, { oldHome: process.argv[3] })
const meta = Object.fromEntries(tools.map(tool => [tool.name, tool.output.presentationMeta === undefined ? null : tool.output.presentationMeta({}, 'x')]))
console.log(JSON.stringify({ kind: d.kind, target: d.target, match, started, startInvalid, node, meta }))
"""


@unittest.skipUnless(
    (DIST / "final-definition.js").is_file() and (DIST / "index.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class F35Ac4DefinitionUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        old_home = tempfile.mkdtemp(prefix="f35-oldhome-")
        cls.addClassCleanup(shutil.rmtree, old_home, ignore_errors=True)
        home = tempfile.mkdtemp(prefix="f35-home-")
        cls.addClassCleanup(shutil.rmtree, home, ignore_errors=True)
        env = {**os.environ, "DSH_HOME": home}
        completed = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                str(DIST / "final-definition.js"),
                str(DIST / "index.js"),
                old_home,
            ],
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.r = json.loads(completed.stdout)

    def test_identity(self):
        self.assertEqual(
            (self.r["kind"], self.r["target"]), ("watt-code-final", "chat")
        )

    def test_claims_only_valid_conclusion_calls(self):
        m = self.r["match"]
        self.assertEqual(
            m["complete"], {"id": "c1", "role": "start", "exclusive": True}
        )
        self.assertEqual(m["giveUp"], {"id": "c1", "role": "start", "exclusive": True})
        for name in ("invalidArgs", "notJson", "otherTool", "wait"):
            self.assertIsNone(m[name], name)

    def test_claims_only_results_with_the_conclusion_meta(self):
        m = self.r["match"]
        self.assertEqual(
            m["resultComplete"], {"id": "c1", "role": "update", "exclusive": True}
        )
        self.assertEqual(
            m["resultGiveUp"], {"id": "c1", "role": "update", "exclusive": True}
        )
        for name in (
            "resultNoMeta",
            "resultOtherMeta",
            "resultMetaArray",
            "resultNotAppend",
        ):
            self.assertIsNone(m[name], name)

    def test_never_claims_streaming_chunks_or_other_events(self):
        self.assertIsNone(self.r["match"]["liveChunk"])
        self.assertIsNone(self.r["match"]["userMessage"])

    def test_state_comes_from_the_call_arguments(self):
        self.assertEqual(
            self.r["started"],
            {"message": {"outcome": "complete", "text": "**done**"}, "result": False},
        )
        self.assertEqual(self.r["startInvalid"], "refused")

    def test_node_is_turn_level_and_settles_on_result_or_closed_step(self):
        n = self.r["node"]
        self.assertIsNone(n["noState"])
        for name in ("open", "stepClosed", "resultArrived"):
            self.assertEqual(n[name]["kind"], "watt-code-final", name)
            self.assertEqual(n[name]["groupTree"], "turn", name)
            self.assertEqual(n[name]["visibility"], "visible", name)
            self.assertEqual(n[name]["anchorSeq"], 5, name)
            self.assertEqual(
                n[name]["data"]["message"],
                {"outcome": "complete", "text": "**done**"},
                name,
            )
        self.assertFalse(n["open"]["data"]["settled"])
        self.assertTrue(n["stepClosed"]["data"]["settled"])
        self.assertTrue(n["resultArrived"]["data"]["settled"])

    def test_host_writes_the_meta_only_for_the_two_conclusion_tools(self):
        self.assertEqual(
            self.r["meta"],
            {
                "execute_code": None,
                "complete": {"wattCodeFinal": "complete"},
                "give_up": {"wattCodeFinal": "give_up"},
                "wait": None,
            },
        )


if __name__ == "__main__":
    unittest.main()
