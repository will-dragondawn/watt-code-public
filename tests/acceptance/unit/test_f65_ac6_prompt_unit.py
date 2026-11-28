"""F6.5 AC-6 unit: the prompt ends with the sketch's paragraph, word for word, once.

It follows the rg example of the SWAPPED-OUT CONTEXT section; the variant is the
one for a direct await (pre-verification 3: a 5 MiB file took 27 s, under 30).
The svc paragraph of F6.1 and the model's tools are checked where they were
(test_f61_ac6_prompt_unit.py, the target-DSH test).
"""

import re
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
SKETCH = (
    ROOT / "tests" / "acceptance" / "sketches" / "semantic-service.md"
).read_text()
PARAGRAPH = re.search(
    r"```\n(When you need a conclusion from those cycles.*?)\n```", SKETCH, re.S
).group(1)
RG_EXAMPLE = "    show_to_llm(r.stdout or r.stderr, size=1500)\n"


@unittest.skipUnless(
    (DIST / "index.js").is_file(), "plugin artifacts are missing; run scripts/build.py"
)
class F65Ac6PromptUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            [
                "node",
                "-e",
                "import(process.argv[1]).then(m => process.stdout.write(m.SYSTEM_PROMPT))",
                (DIST / "index.js").as_uri(),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        cls.prompt = completed.stdout

    def test_the_prompt_ends_with_the_sketch_paragraph_after_the_rg_example(self):
        self.assertEqual(len(PARAGRAPH.splitlines()), 5)
        self.assertTrue(self.prompt.endswith(RG_EXAMPLE + PARAGRAPH))
        self.assertEqual(self.prompt.count("svc.semantic"), 2)
        self.assertEqual(self.prompt.count("When you need a conclusion"), 1)

    def test_it_teaches_the_direct_await_and_the_fallback(self):
        self.assertIn("    r = await ask(AskRequest(question=", PARAGRAPH)
        self.assertNotIn("svc_bg", PARAGRAPH)
        self.assertIn("files=[File(path=str(SWAPPED_OUT))]", PARAGRAPH)
        self.assertIn("sections=[Section(line_start=4120)]", PARAGRAPH)
        self.assertTrue(
            PARAGRAPH.endswith(
                "If svc.semantic cannot be imported it is not available in this runtime: use rg and read_file."
            )
        )


if __name__ == "__main__":
    unittest.main()
