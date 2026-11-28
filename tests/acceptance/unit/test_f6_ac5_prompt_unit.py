"""F6 AC-5 unit: the prompt's last section is the sketch's, and the placeholder is F5's template.

F6.5 appends one paragraph to that section (its own test pins it); the section's
own six lines stay as they are.
"""

import json
import re
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
SKETCH = (ROOT / "tests" / "acceptance" / "sketches" / "history-lookup.md").read_text()
SECTION = re.search(r"```\n(# SWAPPED-OUT CONTEXT\n.*?)\n```", SKETCH, re.S).group(1)
# The F5 template, written out: nothing in it may change with this feature.
PLACEHOLDER = (
    "[context swapped out: cycles 000003-000041 (000039 cycles) are no longer in "
    "your context; the original messages are kept in the session log]"
)


@unittest.skipUnless(
    (DIST / "index.js").is_file(), "plugin artifacts are missing; run scripts/build.py"
)
class F6Ac5PromptUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        script = (
            "Promise.all([import(process.argv[1]), import(process.argv[2])]).then(([m, s]) =>"
            " console.log(JSON.stringify({prompt: m.SYSTEM_PROMPT, placeholder: s.placeholderText(3, 41)})))"
        )
        completed = subprocess.run(
            [
                "node",
                "-e",
                script,
                (DIST / "index.js").as_uri(),
                (DIST / "swap.js").as_uri(),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        cls.texts = json.loads(completed.stdout)

    def test_the_prompt_ends_with_the_sketch_section(self):
        self.assertEqual(len(SECTION.splitlines()), 6)
        # The last section; what follows it is F6.5's paragraph, not another section.
        before, section, after = self.texts["prompt"].rpartition("\n\n" + SECTION)
        self.assertEqual(section, "\n\n" + SECTION)
        self.assertTrue(after.startswith("\nWhen you need a conclusion"), after[:60])
        self.assertNotIn("\n# ", after)
        self.assertEqual(self.texts["prompt"].count("# SWAPPED-OUT CONTEXT"), 1)

    def test_the_placeholder_is_the_f5_template(self):
        self.assertEqual(self.texts["placeholder"], PLACEHOLDER)
        self.assertNotIn("SWAPPED_OUT", self.texts["placeholder"])
