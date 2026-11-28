"""system-prompt AC-4 unit: an output attempt that cannot reach the model gets one fixed hint.

The runtime decides from the cell's syntax tree and flags the result; the host
appends UNSHOWN_TEXT as the last line, outside the result limit. The hint is a
fixed text: nothing the cell printed is ever part of it (invariant 1).
"""

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
HELPER = Path(__file__).resolve().parent / "helpers" / "f15_unit.mjs"
PLUGIN = ROOT / "packages" / "dsh-plugin"
sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402

runtime_cell = sys.modules["cell"]  # loaded by f2_shell with the runtime package

CUT = "[truncated by execute_code: 2048 of 2050 bytes]"

# The system-prompt AC-4 table, row by row,
# plus a few neighbours of each rule.
HINT = [
    'print("x")',
    'show_to_llm("a", size=10); print("x")',
    'def f(): print("x")',
    "help(sh)",
    'r = sh("echo hi"); r.stdout',
    "x = 1; x",
    'r = sh("echo hi"); r.returncode, r.stdout',
    'read_file("a.py", limit=20)',
    'import sys\nprint("x", file=sys.stderr)',
    'import sys\nprint("x", file=sys.stdout)',
    "import contextlib, io\nb = io.StringIO()\nwith contextlib.redirect_stdout(b):\n    help(sh)\nshow_to_llm(b.getvalue(), size=2000)",
    'print("x"); raise ValueError("e")',
    "a == b",
    "r.stdout[0]",
    "if x:\n    read_file(p)",
]
NO_HINT = [
    "import inspect; show_to_llm(inspect.getdoc(sh), size=2000)",
    'print("x", file=open(p, "w"))',
    "write_file(\"a.py\", r'''print(\"x\")''')",
    '# print("x")\ny = 1',
    "edit_file(p, a, b)",
    'sh("echo hi")',
    "import this",
    'x = read_file("a.py"); show_to_llm(x, size=500)',
    "dump(r.stdout)",
    "await asyncio.sleep(0)",
    '"just a string"',
    "",
]


def unshown(code: str) -> bool:
    tree = compile(
        code,
        "<cell>",
        "exec",
        flags=ast.PyCF_ONLY_AST | ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
    )
    return runtime_cell.unshown_output(tree)


class SystemPromptAc4DetectionUnit(unittest.TestCase):
    def test_the_table(self):
        for code in HINT:
            self.assertTrue(unshown(code), code)
        for code in NO_HINT:
            self.assertFalse(unshown(code), code)


class SystemPromptAc4CellUnit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="sp-ac4-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.server = f2_shell.server(str(self.root))

    def run_cell(self, code: str) -> dict:
        return f2_shell.run(self.server, code)

    def test_the_flag_is_present_only_on_a_hit(self):
        hit = self.run_cell('print("sp-ac4-sentinel")')
        self.assertEqual(
            hit, {"outputs": [], "outcome": {"kind": "ok"}, "unshown": True}
        )
        miss = self.run_cell("y = 1")
        self.assertEqual(miss, {"outputs": [], "outcome": {"kind": "ok"}})

    def test_shown_content_and_the_flag_come_together(self):
        result = self.run_cell('show_to_llm("a", size=10); print("x")')
        self.assertEqual(result["outputs"], [{"text": "🔵 [INFO] a"}])
        self.assertIs(result["unshown"], True)

    def test_a_model_error_keeps_the_flag_and_the_traceback(self):
        result = self.run_cell('print("x"); raise ValueError("e")')
        self.assertEqual(result["outcome"]["kind"], "model_error")
        self.assertIn("ValueError: e", result["outcome"]["traceback"])
        self.assertIs(result["unshown"], True)

    def test_syntax_errors_carry_no_flag_and_stay_model_errors(self):
        # The second one parses but fails when the tree is compiled.
        for code in ('print("x"', 'print("x"); return'):
            result = self.run_cell(code)
            self.assertEqual(result["outcome"]["kind"], "model_error", code)
            self.assertIn("SyntaxError", result["outcome"]["traceback"], code)
            self.assertNotIn("unshown", result, code)

    def test_the_flag_does_not_leak_into_the_next_cell(self):
        self.run_cell('print("x")')
        self.assertNotIn("unshown", self.run_cell("y = 1"))
        self.run_cell('print("x")')
        self.assertNotIn("unshown", self.run_cell('print("x"'))

    def test_getdoc_shows_the_stub_without_a_hint(self):
        result = self.run_cell(
            "import inspect; show_to_llm(inspect.getdoc(sh), size=2000)"
        )
        self.assertNotIn("unshown", result)
        self.assertEqual(
            result["outputs"], [{"text": "🔵 [INFO] " + f2_shell.shell.SH_DOC}]
        )

    def test_library_and_subprocess_output_is_not_an_attempt(self):
        result = self.run_cell('import this\nr = sh("echo hi")\nsh("echo again")')
        self.assertEqual(result, {"outputs": [], "outcome": {"kind": "ok"}})

    def test_a_function_defined_earlier_is_not_tracked(self):
        self.assertIs(self.run_cell("def dump(v): print(v)")["unshown"], True)
        self.assertNotIn("unshown", self.run_cell('dump("x")'))


@unittest.skipUnless(
    (PLUGIN / "dist" / "finalize.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class SystemPromptAc4RenderUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            ["node", str(HELPER), "unshown"],
            env={**os.environ, "F15_PLUGIN_ROOT": str(PLUGIN)},
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise AssertionError(f"{completed.stdout}\n{completed.stderr}")
        cls.r = json.loads(completed.stdout.strip().splitlines()[-1])
        cls.hint = cls.r["text"]

    def test_the_hint_is_the_last_line_of_the_three_outcomes(self):
        self.assertEqual(self.r["ok"], self.hint)
        self.assertEqual(self.r["shown"], f"a\n{self.hint}")
        self.assertEqual(self.r["error"], f"T\na\n{self.hint}")
        self.assertEqual(
            self.r["interrupted"],
            f"This execution was interrupted; existing variables are kept.\n{self.hint}",
        )
        self.assertEqual(self.r["absent"], "a")

    def test_the_hint_is_outside_the_result_limit(self):
        self.assertEqual(self.r["over"], "x" * 2048 + "\n" + CUT + "\n" + self.hint)

    def test_other_outcomes_have_no_hint(self):
        for name in ("busy", "noSelection"):
            self.assertNotIn(self.hint, self.r[name], name)

    def test_any_other_value_of_the_field_is_refused(self):
        failed = (
            "The tool failed; the result cannot be shown safely. See the runtime log."
        )
        self.assertEqual(self.r["isFalse"], failed)
        self.assertEqual(self.r["isString"], failed)


if __name__ == "__main__":
    unittest.main()
