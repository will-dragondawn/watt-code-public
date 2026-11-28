"""F6.3 AC-4 unit: the prompt and the wait description carry the sketch's fixed texts, word for word."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f63_texts  # noqa: E402

DIST = f63_texts.ROOT / "packages" / "dsh-plugin" / "dist"


@unittest.skipUnless(
    (DIST / "index.js").is_file(), "plugin artifacts are missing; run scripts/build.py"
)
class F63Ac4TextUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            [
                "node",
                "-e",
                "import(process.argv[1]).then(m => console.log(JSON.stringify("
                "{prompt: m.SYSTEM_PROMPT, wait: m.WAIT_DESCRIPTION})))",
                (DIST / "index.js").as_uri(),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        cls.texts = json.loads(completed.stdout)

    def test_the_wait_description(self):
        self.assertEqual(self.texts["wait"], f63_texts.WAIT_DESCRIPTION)
        self.assertIn("sh_bg() or svc_bg()", self.texts["wait"])

    def test_each_rewritten_line_is_in_the_prompt_once(self):
        lines = self.texts["prompt"].split("\n")
        for text in (
            f63_texts.TOP_LEVEL_AWAIT,
            f63_texts.SH_BG_SIGNATURE,
            f63_texts.SH_BG_FIRST_SENTENCE,
            f63_texts.JOBS_LINE,
            f63_texts.RULE_2,
            f63_texts.RULE_3,
        ):
            self.assertEqual(lines.count(text), 1, text)

    def test_the_svc_bg_entry_follows_the_svc_paragraph_in_functions(self):
        prompt = self.texts["prompt"]
        self.assertEqual(len(f63_texts.SVC_BG.splitlines()), 8)
        self.assertEqual(prompt.count("\n\n" + f63_texts.SVC_BG + "\n\n"), 1)
        svc = prompt.index("\nsvc\nServices registered")
        entry = prompt.index(f63_texts.SVC_BG)
        self.assertLess(prompt.index("# FUNCTIONS\n"), svc)
        self.assertLess(svc, entry)
        self.assertLess(entry, prompt.index("# RULES\n"))


if __name__ == "__main__":
    unittest.main()
