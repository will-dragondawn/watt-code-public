"""F2 AC-6 unit: one fixed text for help(sh) and the system prompt; the raw-literal rule works."""

import pydoc
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402

PRESET = f2_shell.ROOT / "packages" / "dsh-plugin" / "dist" / "index.js"


class F2Ac6ShTextUnit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="f2-ac6-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.server = f2_shell.server(str(self.root))

    def test_help_shows_the_fixed_text(self):
        sh = self.server.cell.namespace["sh"]
        self.assertEqual(sh.__doc__, f2_shell.shell.SH_DOC)
        self.assertIn(f2_shell.shell.SH_DOC.splitlines()[1], pydoc.render_doc(sh))
        self.assertTrue(
            f2_shell.shell.SH_DOC.startswith(
                "sh(command: str, *, cwd: str | os.PathLike[str] | None = None, timeout: float | None = 120)"
            )
        )

    @unittest.skipUnless(
        PRESET.is_file(), "plugin artifacts are missing; run scripts/build.py"
    )
    def test_the_system_prompt_carries_the_same_text(self):
        prompt = subprocess.run(
            [
                "node",
                "-e",
                f"import({str(PRESET)!r}).then(m => process.stdout.write(m.SYSTEM_PROMPT))",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout
        self.assertIn(f2_shell.shell.SH_DOC, prompt)
        self.assertNotIn("venv", prompt.replace(f2_shell.shell.SH_DOC, ""))

    def run_ok(self, code: str) -> None:
        result = f2_shell.run(self.server, code)
        self.assertEqual(result["outcome"], {"kind": "ok"}, result)

    def test_the_prompt_example_writes_exact_bytes(self):
        # The model writes a source file containing a literal backslash-n the documented way.
        self.run_ok(
            "from pathlib import Path\n"
            f"Path({str(self.root / 'a.py')!r}).write_text(r'''print(\"a\\nb\")\n''')"
        )
        self.assertEqual((self.root / "a.py").read_bytes(), b'print("a\\nb")\n')
        self.assertEqual(
            f2_shell.shell.subprocess.run(
                ["python3", "a.py"], cwd=self.root, capture_output=True, text=True
            ).stdout,
            "a\nb\n",
        )

    def test_triple_single_quotes_switch_to_triple_double(self):
        self.run_ok(
            "from pathlib import Path\n"
            f"Path({str(self.root / 'q.py')!r}).write_text(r\"\"\"s = '''x'''\n\"\"\")"
        )
        self.assertEqual((self.root / "q.py").read_text(), "s = '''x'''\n")

    def test_content_ending_in_a_quote_keeps_its_bytes(self):
        self.run_ok(
            "from pathlib import Path\n"
            f'Path({str(self.root / "e.txt")!r}).write_text(r"""ends with \'""")'
        )
        self.assertEqual((self.root / "e.txt").read_bytes(), b"ends with '")

    def test_a_multiline_command_ending_in_a_quote(self):
        self.run_ok("out = sh(r'''printf '%s\\n' one\necho 'two'\n''').stdout")
        self.assertEqual(self.server.cell.namespace["out"], "one\ntwo\n")


if __name__ == "__main__":
    unittest.main()
