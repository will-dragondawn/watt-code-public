"""F2.5 AC-6 unit: the wait texts and the sh timeout hint are the sketch's fixed texts, word for word.

The system prompt text is checked by the system-prompt feature's AC-1 test.
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402
import f63_texts  # noqa: E402

PRESET = f2_shell.ROOT / "packages" / "dsh-plugin" / "dist" / "index.js"

# service-background-calls rewrote the description: background calls count too.
WAIT_DESCRIPTION = f63_texts.WAIT_DESCRIPTION
WAIT_PARAMETER = "What you are waiting for, in one short user-facing sentence."
WAIT_REJECTED = "No background job is running; continue the task or finish with complete or give_up."
TIMEOUT_HINT = "For long-running commands use sh_bg(...) and then call the wait tool; you will be woken when the job ends."


@unittest.skipUnless(
    PRESET.is_file(), "plugin artifacts are missing; run scripts/build.py"
)
class F25Ac6TextUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        script = (
            "import(process.argv[1]).then(m => console.log(JSON.stringify({"
            "description: m.WAIT_DESCRIPTION, parameter: m.WAIT_PARAMETER, rejected: m.WAIT_REJECTED})))"
        )
        completed = subprocess.run(
            ["node", "-e", script, PRESET.as_uri()],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        cls.texts = json.loads(completed.stdout)

    def test_wait_texts(self):
        self.assertEqual(self.texts["description"], WAIT_DESCRIPTION)
        self.assertEqual(self.texts["parameter"], WAIT_PARAMETER)
        self.assertEqual(self.texts["rejected"], WAIT_REJECTED)

    def test_sh_timeout_points_to_sh_bg_and_wait(self):
        sh = f2_shell.server(str(f2_shell.ROOT)).cell.namespace["sh"]
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            sh("sleep 5", timeout=0.2)
        self.assertEqual(
            str(caught.exception),
            f"Command 'sleep 5' timed out after 0.2 seconds {TIMEOUT_HINT}",
        )


if __name__ == "__main__":
    unittest.main()
