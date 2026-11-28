"""The fixed context line that opens every execute_code result (invariant 1).

`contextLine` takes the numbers from the request that made the call only; the
execute_code tool puts the line first, before the cell's own output, and leaves
it out when a number is unknown.
"""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PARALLEL = True
ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"


def node(script: str, *args: str) -> None:
    subprocess.run(
        ["node", "--input-type=module", "-e", script, *args], check=True, timeout=60
    )


class ExecuteContextLine(unittest.TestCase):
    def test_the_line_uses_the_request_that_made_this_call_only(self):
        node(
            r"""
import assert from 'node:assert/strict'
const {contextLine} = await import(process.argv[1])
const window = {type: 'request/context', seq: 1, data: {contextWindow: 1048576}}
const reply = (seq, usage, ids) => ({type: 'assistant/message', seq, data: {usage, message: {content: ids.map(id => ({type: 'tool-call', id}))}}})
const events = [window, reply(2, {inputTokens: 1000, cacheReadTokens: 206000, cacheWriteTokens: 178}, ['a', 'b'])]
const line = '[context at the start of this step: 207,178 / 1,048,576 tokens]'
assert.equal(contextLine(events, 'a'), line)
assert.equal(contextLine(events, 'b'), line)
assert.equal(contextLine(events, 'other'), null)
assert.equal(contextLine(events, undefined), null)
assert.equal(contextLine([...events, reply(3, {inputTokens: 5}, ['c'])], 'a'), null)
assert.equal(contextLine([window, reply(2, undefined, ['a'])], 'a'), null)
assert.equal(contextLine([reply(2, {inputTokens: 5}, ['a'])], 'a'), null)
""",
            (DIST / "context-line.js").as_uri(),
        )

    def test_the_tool_result_opens_with_the_line_and_omits_it_when_unknown(self):
        old_home = tempfile.mkdtemp(prefix="context-line-oldhome-")
        self.addCleanup(shutil.rmtree, old_home, ignore_errors=True)
        node(
            r"""
import assert from 'node:assert/strict'
const [indexPath, oldHome] = process.argv.slice(1)
const preset = await import(indexPath)
const tools = []
preset.apply({
  tools: { register(definition) { tools.push(definition) }, restrict() {} },
  systemPrompt: new Proxy({}, { get: () => () => () => {} }),
  wattCodeRuntime: {
    ensureSession() {},
    outputLimits: async () => ({ showMaxBytes: 2048, resultMaxBytes: 2048 }),
    execute: async () => ({ outputs: [{ text: 'cell output' }], outcome: { kind: 'ok' } }),
    lastExecution: () => undefined,
  },
  on() {},
  effect() {},
}, { oldHome })
const definition = tools.find(entry => entry.name === 'execute_code')
const window = { type: 'request/context', seq: 1, data: { contextWindow: 1048576 } }
const reply = { type: 'assistant/message', seq: 2, data: { usage: { inputTokens: 3801 }, message: { content: [{ type: 'tool-call', id: 'call-1' }] } } }
async function run(events, rootCallId) {
  const exec = {
    signal: new AbortController().signal,
    rootCallId,
    agent: { session: { header: { id: 's', cwd: '/w' }, snapshotEvents: () => events, requestHeader: () => ({ config: { provider: 'p', model: 'm' } }) }, options: {}, ctx: { get: () => undefined } },
  }
  const value = await definition.execute({ code: 'pass' }, exec)
  return definition.finalizeContent(exec, { value }).map(block => block.text)
}
const shown = await run([window, reply], 'call-1')
assert.equal(shown[0], '[context at the start of this step: 3,801 / 1,048,576 tokens]\n')
// Joined the way the client shows a result without images: the output starts on its own line.
assert.ok(shown.join('').startsWith('[context at the start of this step: 3,801 / 1,048,576 tokens]\ncell output'))
assert.ok(shown.slice(1).join('').includes('cell output'))
assert.equal(shown.filter(text => text.includes('[context')).length, 1)
for (const [events, id] of [[[window, reply], 'call-2'], [[reply], 'call-1'], [[window, reply], undefined]]) {
  const texts = await run(events, id)
  assert.ok(!texts.some(text => text.includes('[context')), JSON.stringify(texts))
  assert.ok(texts.join('').includes('cell output'))
}
""",
            (DIST / "index.js").as_uri(),
            old_home,
        )
