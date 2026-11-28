"""F6.1 AC-6 unit: the prompt carries the sketch's svc paragraph word for word, once, in the FUNCTIONS section."""

import re
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
SKETCH = (ROOT / "tests" / "acceptance" / "sketches" / "service-use.md").read_text()
SECTION = re.search(r"```\n(svc\nServices registered.*?)\n```", SKETCH, re.S).group(1)


@unittest.skipUnless(
    (DIST / "index.js").is_file(), "plugin artifacts are missing; run scripts/build.py"
)
class F61Ac6PromptUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            [
                "node",
                "-e",
                "import(process.argv[1]).then(m => process.stdout.write(m.SYSTEM_PROMPT))",
                (DIST / "index.js").as_uri(),
            ],  # fmt: skip
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        cls.prompt = completed.stdout

    def test_the_paragraph_is_the_sketch_text(self):
        self.assertEqual(len(SECTION.splitlines()), 11)
        self.assertEqual(self.prompt.count("\n\n" + SECTION + "\n\n"), 1)
        self.assertEqual(self.prompt.count("svc.ToolError"), 1)

    def test_it_is_an_entry_of_the_functions_section(self):
        functions = self.prompt.index("# FUNCTIONS\n")
        rules = self.prompt.index("# RULES\n")
        self.assertLess(functions, self.prompt.index(SECTION))
        self.assertLess(self.prompt.index(SECTION), rules)

    def test_it_names_no_registered_service(self):
        # Placeholders only: the text does not change with what is registered.
        self.assertIn("from svc.<namespace> import <function>, <Request>", SECTION)
        self.assertNotIn("reader", self.prompt)


if __name__ == "__main__":
    unittest.main()
