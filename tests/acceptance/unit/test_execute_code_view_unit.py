"""Unit: the execute_code conversation row shows the code as Python and the result as text.

The compiled client module is loaded under Node with `react` and the DSH
primitives stubbed, so the row's element tree can be inspected directly.
"""

import json
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
MODULE = (
    ROOT
    / "packages"
    / "dsh-plugin"
    / "dist"
    / ".client"
    / "client"
    / "execute-code-view.js"
)

SCRIPT = r"""
// The compiled file is CommonJS inside a "type": "module" package (the client
// bundler wraps it), so evaluate it with a CommonJS wrapper and stubbed requires.
const stubs = {
  react: { createElement: (type, props, ...children) => ({ type: typeof type === 'function' ? type.name : type, props: props ?? {}, children: children.flat() }) },
  '@deepseek-ai/dsh-client-ui-primitives': { CodeBlock: function CodeBlock() {} },
}
const source = require('fs').readFileSync(process.argv[1], 'utf8')
const module_ = { exports: {} }
new Function('require', 'exports', 'module', source)(request => stubs[request], module_.exports, module_)
const view = module_.exports
const find = (node, type) => node === null || typeof node !== 'object' ? []
  : [...(node.type === type ? [node] : []), ...node.children.flatMap(child => find(child, type))]
const render = (phase, block, expanded) => view.ExecuteCodeView({ phase, block, useDisclosure: () => ({ expanded, toggle() {} }) })
const code = 'import os\nprint("hi")\n'
const settled = { args: { code }, content: [{ type: 'text', text: 'out' }], isError: false }
const open = render('result', settled, true)
const closed = render('result', settled, false)
const raw = render('start', { phase: 'start', args: {}, argsRaw: JSON.stringify({ code: 'x = 1' }) }, true)
const failed = render('result', { args: { code }, content: [], isError: true }, false)
const stopped = render('result', { args: { code }, content: [], isError: true, error: { code: 'interrupted' } }, false)
const text = node => JSON.stringify(node)
console.log(JSON.stringify({
  codeBlock: find(open, 'CodeBlock').map(node => ({ code: node.props.code, lang: node.props.lang, streaming: node.props.streaming })),
  output: find(open, 'pre').map(node => node.children.join('')),
  closedBlocks: find(closed, 'CodeBlock').length,
  closedHasFirstLine: text(closed).includes('import os'),
  rawCode: find(raw, 'CodeBlock').map(node => node.props.code),
  rawOutput: find(raw, 'pre').length,
  failed: text(failed).includes('Error'),
  stopped: text(stopped).includes('Stopped'),
  emptyOutput: find(render('result', { args: { code }, content: [] }, true), 'pre').map(node => node.children.join('')),
}))
"""


@unittest.skipUnless(
    MODULE.is_file(), "plugin artifacts are missing; run scripts/build.py"
)
class ExecuteCodeViewUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            ["node", "-e", SCRIPT, str(MODULE)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.result = json.loads(completed.stdout)

    def test_expanded_row_highlights_the_code_as_python(self):
        self.assertEqual(
            self.result["codeBlock"],
            [
                {
                    "code": 'import os\nprint("hi")\n',
                    "lang": "python",
                    "streaming": False,
                }
            ],
        )

    def test_settled_row_shows_the_result_text(self):
        self.assertEqual(self.result["output"], ["out"])
        self.assertEqual(self.result["emptyOutput"], ["(no output)"])

    def test_collapsed_row_shows_only_the_first_line(self):
        self.assertEqual(self.result["closedBlocks"], 0)
        self.assertTrue(self.result["closedHasFirstLine"])

    def test_running_row_reads_raw_arguments_and_has_no_result(self):
        self.assertEqual(self.result["rawCode"], ["x = 1"])
        self.assertEqual(self.result["rawOutput"], 0)

    def test_error_and_stopped_are_labelled(self):
        self.assertTrue(self.result["failed"])
        self.assertTrue(self.result["stopped"])


if __name__ == "__main__":
    unittest.main()
