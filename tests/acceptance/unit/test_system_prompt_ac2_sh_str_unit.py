"""system-prompt AC-2 unit: sh and sh_bg take a str only; the string form is unchanged."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402

SH_ERROR = "sh(command) must be a str"
SH_BG_ERROR = "sh_bg(command) must be a str"


class SystemPromptAc2ShStrUnit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="sp-ac2-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.server = f2_shell.server(str(self.root))
        self.ns = self.server.cell.namespace
        self.log = Path(self.server.commands_log.path)

    def log_text(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    def test_a_list_is_refused_and_nothing_runs(self):
        before = self.log_text()
        for command in (
            ["touch", "sentinel"],
            ("touch", "sentinel"),
            b"touch sentinel",
        ):
            with self.assertRaises(TypeError) as caught:
                self.ns["sh"](command)
            self.assertEqual(str(caught.exception), SH_ERROR)
            with self.assertRaises(TypeError) as caught:
                self.ns["sh_bg"](command, purpose="p")
            self.assertEqual(str(caught.exception), SH_BG_ERROR)
        self.assertFalse((self.root / "sentinel").exists())
        self.assertEqual(self.log_text(), before)
        self.assertEqual(self.ns["jobs"](), [])

    def test_uncaught_it_is_a_model_error_with_the_fixed_text(self):
        for code, text in (
            ('sh(["rg", "-n", "x", "."])', SH_ERROR),
            ('sh_bg(["sleep", "1"], purpose="p")', SH_BG_ERROR),
        ):
            result = f2_shell.run(self.server, code)
            self.assertEqual(result["outcome"]["kind"], "model_error", code)
            self.assertEqual(result["outcome"]["traceback"], text, code)

    def test_the_model_can_catch_it(self):
        result = f2_shell.run(
            self.server,
            'try:\n    sh(["ls"])\nexcept TypeError as error:\n    show_to_llm(str(error), size=64)',
        )
        self.assertEqual(result["outcome"], {"kind": "ok"})
        self.assertEqual(result["outputs"], [{"text": f"🔵 [INFO] {SH_ERROR}"}])

    def test_a_raw_string_command_reaches_bash_verbatim(self):
        (self.root / "fixture.txt").write_text('first\na$b\\d"c\nlast\n')
        command = "rg -nF 'a$b\\d\"c' fixture.txt"
        result = f2_shell.run(self.server, "r = sh(r'''" + command + "''')")
        self.assertEqual(result["outcome"], {"kind": "ok"}, result)
        completed = self.ns["r"]
        self.assertEqual(completed.stdout, '2:a$b\\d"c\n')
        self.assertEqual(completed.args, command)


if __name__ == "__main__":
    unittest.main()
