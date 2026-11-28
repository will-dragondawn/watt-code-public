"""F3.5 AC-2/AC-3 unit: the turn-level conclusion node and the generic tool row.

The compiled client module is loaded under Node with `react` and the DSH
primitives stubbed (as in test_execute_code_view_unit.py), so the rows'
element trees can be inspected directly.
"""

import json
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
CLIENT = ROOT / "packages" / "dsh-plugin" / "dist" / ".client"
MODULE = CLIENT / "client" / "final-view.js"

LONG = "# 标题\n\n" + "结论" * 10000 + "\n\n- a\n- b\n"

SCRIPT = r"""
// The compiled files are CommonJS inside a "type": "module" package, so they
// are evaluated with a CommonJS wrapper; relative requires load siblings the same way.
const fs = require('fs')
const path = require('path')
const stubs = {
  react: { createElement: (type, props, ...children) => ({ type: typeof type === 'function' ? type.name : type, props: props ?? {}, children: children.flat() }) },
  '@deepseek-ai/dsh-client-ui-primitives': { MarkdownText: function MarkdownText() {} },
}
const load = file => {
  const module_ = { exports: {} }
  const requireFrom = request => request.startsWith('.')
    ? load(path.resolve(path.dirname(file), request))
    : stubs[request]
  new Function('require', 'exports', 'module', fs.readFileSync(file, 'utf8'))(requireFrom, module_.exports, module_)
  return module_.exports
}
const view = load(process.argv[1])
const long = process.argv[2]
const all = node => node === null || typeof node !== 'object' ? [] : [node, ...node.children.flatMap(all)]
const texts = node => all(node).flatMap(item => item.children.filter(child => typeof child === 'string'))
const dots = node => all(node).filter(item => item.props['aria-hidden'] === true).map(item => item.props.style.background)
const summary = node => ({
  label: node.props['aria-label'],
  texts: texts(node),
  dots: dots(node),
  markdown: all(node).filter(item => item.type === 'MarkdownText').map(item => ({ text: item.props.text, streaming: item.props.streaming })),
  pre: all(node).filter(item => item.type === 'pre').map(item => item.children.join('')),
  expandable: all(node).some(item => 'aria-expanded' in item.props),
})
const node = (outcome, text, settled) => view.FinalNodeView({ node: { data: { message: { outcome, text }, settled } } })
const row = view.FinalToolRow
const args = (field, value) => JSON.stringify({ [field]: value })
console.log(JSON.stringify({
  complete: summary(node('complete', long, true)),
  giveUp: summary(node('give_up', '缺少权限', true)),
  unsettled: summary(node('complete', '结论', false)),
  preparing: summary(row({ phase: 'preparing', block: { argsRaw: '{"content": "半截' } })),
  start: summary(row({ phase: 'start', block: { argsRaw: args('preamble', '放弃理由') } })),
  notJson: summary(row({ phase: 'result', block: { call: { argsRaw: '{oops' }, isError: false } })),
  extraField: summary(row({ phase: 'result', block: { call: { argsRaw: '{"content":"x","more":"y"}' }, isError: false } })),
  errored: summary(row({ phase: 'result', block: { call: { argsRaw: args('content', 'done') }, isError: true } })),
  interrupted: summary(row({ phase: 'result', block: { call: { argsRaw: args('preamble', 'p') }, isError: true, error: { code: 'interrupted' } } })),
  validSettled: summary(row({ phase: 'result', block: { call: { argsRaw: args('content', 'ok') }, isError: false } })),
}))
"""

GREEN, RED, GRAY = "#22a06b", "#e5484d", "rgb(173, 178, 184)"


@unittest.skipUnless(
    MODULE.is_file(), "plugin artifacts are missing; run scripts/build.py"
)
class F35Ac2Ac3ViewUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            ["node", "-e", SCRIPT, str(MODULE), LONG],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.rows = json.loads(completed.stdout)

    # AC-2

    def test_complete_is_a_green_dot_labelled_and_the_whole_text_as_markdown(self):
        row = self.rows["complete"]
        self.assertEqual(row["dots"], [GREEN])
        self.assertIn("Completed", row["texts"])
        self.assertEqual(row["label"], "Completed")
        self.assertEqual(row["markdown"], [{"text": LONG, "streaming": False}])
        self.assertFalse(row["expandable"])

    def test_give_up_is_a_red_dot_labelled_and_the_whole_text(self):
        row = self.rows["giveUp"]
        self.assertEqual(row["dots"], [RED])
        self.assertIn("Not completed", row["texts"])
        self.assertEqual(row["markdown"], [{"text": "缺少权限", "streaming": False}])
        self.assertFalse(row["expandable"])

    # AC-3

    def test_before_the_call_settles_only_a_neutral_pending_line(self):
        for name in ("unsettled", "preparing", "start"):
            row = self.rows[name]
            self.assertEqual(row["dots"], [GRAY], name)
            self.assertEqual(row["texts"], ["Finishing…"], name)
            self.assertEqual(row["markdown"], [], name)
            self.assertEqual(row["pre"], [], name)

    def test_a_settled_tool_row_is_never_a_conclusion(self):
        # Valid calls are claimed by the turn-level node, so the row shows the
        # raw arguments without an outcome even for valid, successful ones.
        expected = {
            "notJson": "{oops",
            "extraField": '{"content":"x","more":"y"}',
            "errored": '{"content":"done"}',
            "interrupted": '{"preamble":"p"}',
            "validSettled": '{"content":"ok"}',
        }
        for name, raw in expected.items():
            row = self.rows[name]
            self.assertEqual(row["dots"], [GRAY], name)
            self.assertIn("Invalid finishing call", row["texts"], name)
            self.assertNotIn("Completed", row["texts"], name)
            self.assertNotIn("Not completed", row["texts"], name)
            self.assertEqual(row["markdown"], [], name)
            self.assertEqual(row["pre"], [raw], name)


if __name__ == "__main__":
    unittest.main()
