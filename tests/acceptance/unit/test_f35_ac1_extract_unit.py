"""F3.5 AC-1 unit: visibleFinalMessage accepts only a valid complete/give_up call.

The built module is imported directly under Node (no React, no DOM). The
field names are checked against the tools src/index.ts actually registers.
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

LONG = "## 结论\n\n- 第一点\n- 第二点\n\n```py\nprint(1)\n```\n" + "长" * 20000

SCRIPT = r"""
const [message, preset] = await Promise.all([import(process.argv[1]), import(process.argv[2])])
const cases = JSON.parse(process.argv[3])
const results = cases.map(call => message.visibleFinalMessage(call) ?? null)
const tools = []
const ctx = {
  tools: { register(definition) { tools.push(definition) }, restrict() {} },
  systemPrompt: new Proxy({}, { get: () => () => () => {} }),
  wattCodeRuntime: {},
  on() {},
  effect() {},
}
preset.apply(ctx, { oldHome: process.argv[4] })
const registered = Object.fromEntries(tools
  .filter(tool => tool.name === 'complete' || tool.name === 'give_up')
  .map(tool => [tool.name, Object.keys(tool.parameters.properties)]))
console.log(JSON.stringify({ results, fields: message.FINAL_FIELDS, registered }))
"""


def call(name, args=None, *, raw=None, is_error=None):
    item = {
        "name": name,
        "argsRaw": raw
        if raw is not None
        else (None if args is None else json.dumps(args)),
    }
    if is_error is not None:
        item["isError"] = is_error
    return item


VALID = [
    (call("complete", {"content": "done"}), {"outcome": "complete", "text": "done"}),
    (
        call("give_up", {"preamble": "blocked"}),
        {"outcome": "give_up", "text": "blocked"},
    ),
    (
        call("complete", {"content": "  \n多行\n\n结论  \n"}),
        {"outcome": "complete", "text": "  \n多行\n\n结论  \n"},
    ),
    (call("complete", {"content": LONG}), {"outcome": "complete", "text": LONG}),
    (
        call("give_up", {"preamble": ""}, is_error=False),
        {"outcome": "give_up", "text": ""},
    ),
]

INVALID = [
    call("execute_code", {"code": "x"}),
    call("wait", {"waiting_for": "x"}),
    call("Complete", {"content": "x"}),
    {"name": "complete", "argsRaw": None},
    call("complete", raw="{not json"),
    call("complete", raw='["done"]'),
    call("complete", raw='"done"'),
    call("complete", raw="null"),
    call("complete", {}),
    call("complete", {"content": "x", "extra": "y"}),
    call("complete", {"preamble": "x"}),
    call("give_up", {"content": "x"}),
    call("complete", {"content": 3}),
    call("complete", {"content": None}),
    call("complete", {"content": ["x"]}),
    call("complete", {"content": "done"}, is_error=True),
    call("give_up", {"preamble": "blocked"}, is_error=True),
]


@unittest.skipUnless(
    (DIST / "final-message.js").is_file() and (DIST / "index.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class F35Ac1ExtractUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cases = [case for case, _ in VALID] + INVALID
        home = tempfile.mkdtemp(prefix="f35-home-")
        cls.addClassCleanup(shutil.rmtree, home, ignore_errors=True)
        completed = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                (DIST / "final-message.js").as_uri(),
                (DIST / "index.js").as_uri(),
                json.dumps(cases),
                os.path.join(home, "old-home-not-used"),
            ],
            env={**os.environ, "DSH_HOME": home},
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.out = json.loads(completed.stdout)

    def test_valid_calls_return_the_outcome_and_the_verbatim_text(self):
        for index, (case, expected) in enumerate(VALID):
            self.assertEqual(
                self.out["results"][index],
                expected,
                case["argsRaw"][:60] if case["argsRaw"] else case,
            )

    def test_everything_else_is_not_a_conclusion(self):
        offset = len(VALID)
        for index, case in enumerate(INVALID):
            self.assertIsNone(self.out["results"][offset + index], case)

    def test_field_names_match_the_registered_tools(self):
        self.assertEqual(
            self.out["fields"], {"complete": "content", "give_up": "preamble"}
        )
        self.assertEqual(
            self.out["registered"],
            {name: [field] for name, field in self.out["fields"].items()},
        )


if __name__ == "__main__":
    unittest.main()
