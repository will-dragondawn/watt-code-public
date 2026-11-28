"""F2 AC-2 unit: cwd is fixed to the session root; shell state never carries over."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402


class F2Ac2ShCwdUnit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="f2-ac2-root-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.other = Path(tempfile.mkdtemp(prefix="f2-ac2-other-")).resolve()
        self.addCleanup(shutil.rmtree, self.other, ignore_errors=True)
        (self.root / "marker").write_text("root")
        (self.root / "sub").mkdir()
        (self.root / "sub" / "marker").write_text("sub")
        (self.other / "marker").write_text("other")
        self.server = f2_shell.server(str(self.root))
        self.addCleanup(os.chdir, os.getcwd())

    def read(self, code: str):
        result = f2_shell.run(self.server, code)
        self.assertEqual(result["outcome"], {"kind": "ok"}, result)
        return self.server.cell.namespace["out"]

    def test_default_relative_and_absolute_cwd_ignore_chdir(self):
        out = self.read(
            "import os\n"
            f"os.chdir({str(self.other)!r})\n"
            "out = [sh('cat marker').stdout, sh('cat marker', cwd='sub').stdout,\n"
            f"       sh('cat marker', cwd={str(self.other)!r}).stdout, sh('pwd -P').stdout.strip()]"
        )
        self.assertEqual(out, ["root", "sub", "other", str(self.root)])

    def test_pathlike_cwd(self):
        out = self.read(
            "from pathlib import Path\nout = sh('cat marker', cwd=Path('sub')).stdout"
        )
        self.assertEqual(out, "sub")

    def test_cd_and_export_do_not_persist(self):
        out = self.read(
            "sh('cd sub; export F2_STATE=kept')\n"
            "out = sh('cat marker; echo ${F2_STATE:-unset}').stdout"
        )
        self.assertEqual(out, "rootunset\n")

    def test_bad_cwd_and_arguments_are_visible_standard_errors(self):
        cases = {
            "sh('true', cwd='no-such-dir')": "not an existing directory",
            "sh(('ls',))": "sh(command) must be a str",
            "sh('true', cwd=3)": "sh(cwd=...) must be",
            "sh('true', cwd=b'sub')": "sh(cwd=...) must be",
        }
        for code, text in cases.items():
            result = f2_shell.run(self.server, code)
            self.assertEqual(result["outcome"]["kind"], "model_error", code)
            self.assertIn(text, result["outcome"]["traceback"], code)
            self.assertNotIn("shell.py", json.dumps(result), code)

    def test_model_code_can_catch_them_as_standard_types(self):
        out = self.read(
            "out = []\n"
            "try:\n    sh('true', cwd='no-such-dir')\nexcept FileNotFoundError:\n    out.append('fnf')\n"
            "try:\n    sh(1)\nexcept TypeError:\n    out.append('type')\n"
        )
        self.assertEqual(out, ["fnf", "type"])


if __name__ == "__main__":
    unittest.main()
