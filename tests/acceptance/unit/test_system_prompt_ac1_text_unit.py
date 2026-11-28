"""system-prompt AC-1 unit: the prompt and the five docstrings are the sketch's text, word for word.

The expected texts are read from the owner-approved sketch in this repository,
so the code cannot drift from it unnoticed.
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402
import f63_texts  # noqa: E402

DIST = f2_shell.ROOT / "packages" / "dsh-plugin" / "dist"
SKETCH = (
    f2_shell.ROOT / "tests" / "acceptance" / "sketches" / "system-prompt.md"
).read_text()
_START = SKETCH.index("````text\n") + len("````text\n")
# service-background-calls rewrote six lines of it and added the svc_bg entry
# after the svc paragraph; both are that feature's sketch text.
PROMPT = f63_texts.apply(SKETCH[_START : SKETCH.index("\n````", _START)])
# service-use adds one paragraph to the FUNCTIONS section; its text is pinned by
# test_f61_ac6_prompt_unit.py and is cut out here before comparing.
SVC = re.search(
    r"```\n(svc\nServices registered.*?)\n```",
    (
        f2_shell.ROOT / "tests" / "acceptance" / "sketches" / "service-use.md"
    ).read_text(),
    re.S,
).group(1)
# service-relay adds the SESSION_ID line after svc_bg; pinned by test_service_relay_ac4_prompt_unit.py.
SESSION_LINE = re.search(
    r"## system prompt.*?```\n(SESSION_ID: .*?)\n```",
    (
        f2_shell.ROOT / "tests" / "acceptance" / "sketches" / "service-relay.md"
    ).read_text(),
    re.S,
).group(1)
# image-context adds the image_to_llm entry after edit_file; pinned by test_image_context_ac4_layout_unit.py.
IMAGE_TO_LLM = re.search(
    r'IMAGE_TO_LLM_DOC = """\\\n(.*?)"""',
    (
        f2_shell.ROOT / "tests" / "acceptance" / "sketches" / "image-context.md"
    ).read_text(),
    re.S,
).group(1)
FUNCTIONS = ("sh", "sh_bg", "read_file", "write_file", "edit_file")
# The same list as file-tools AC-4: no selectable limit value in model-visible text.
LIMIT_VALUES = re.compile(
    r"\b(?:2048|8192|32768|131072|262144|524288)\b"
    r"|\b(?:2|8|32|128|256|512)\s?(?:KB|KiB|kB)\b"
)


def stub(name: str) -> str:
    """One function's lines in the prompt: from its signature to the next blank line."""
    start = PROMPT.index(f"\n{name}(") + 1
    return PROMPT[start : PROMPT.index("\n\n", start)]


def table_text(label: str) -> str:
    """The fixed text in the sketch's table row that starts with ``label``."""
    row = next(line for line in SKETCH.splitlines() if line.startswith(f"| {label}"))
    return re.search(r"\| `([^`]+)`", row[len(label) :]).group(1)


@unittest.skipUnless(
    (DIST / "index.js").is_file(), "plugin artifacts are missing; run scripts/build.py"
)
class SystemPromptAc1TextUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        script = (
            "Promise.all([import(process.argv[1]), import(process.argv[2])]).then(([m, f]) =>"
            " console.log(JSON.stringify({prompt: m.SYSTEM_PROMPT, unshown: f.UNSHOWN_TEXT})))"
        )
        completed = subprocess.run(
            [
                "node",
                "-e",
                script,
                (DIST / "index.js").as_uri(),
                (DIST / "finalize.js").as_uri(),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        cls.texts = json.loads(completed.stdout)
        added = "\n\n" + SVC + "\n\n" + f63_texts.SVC_BG + "\n\n" + SESSION_LINE
        assert cls.texts["prompt"].count(added) == 1
        cls.texts["prompt"] = cls.texts["prompt"].replace(added, "")
        assert cls.texts["prompt"].count("\n\n" + IMAGE_TO_LLM) == 1
        cls.texts["prompt"] = cls.texts["prompt"].replace("\n\n" + IMAGE_TO_LLM, "")
        cls.ns = f2_shell.server(str(f2_shell.ROOT)).cell.namespace

    def test_the_prompt_is_the_sketch_text(self):
        # history-lookup appends one section; its text is pinned by test_f6_ac5_prompt_unit.py.
        head, separator, tail = self.texts["prompt"].partition(
            "\n\n# SWAPPED-OUT CONTEXT\n"
        )
        self.assertEqual(head, PROMPT)
        self.assertTrue(separator)
        self.assertNotIn("\n# ", tail)

    def test_each_docstring_is_its_stub_in_the_prompt(self):
        for name in FUNCTIONS:
            self.assertEqual(self.ns[name].__doc__, stub(name), name)
            self.assertIn(self.ns[name].__doc__, self.texts["prompt"], name)

    def test_the_code_parameter_and_the_hint_are_the_sketch_texts(self):
        self.assertEqual(
            self.texts["unshown"],
            table_text("未显示提示 `UNSHOWN_TEXT`（`finalize.ts`）"),
        )
        description = table_text("`execute_code` 的 `code` 参数说明")
        self.assertIn(description, (DIST / "index.js").read_text())

    def test_the_documentation_example_runs_as_written_in_a_fresh_runtime(self):
        # Nothing is pre-imported: the example carries its own import.
        example = "import inspect; show_to_llm(inspect.getdoc(obj), size=<bytes>)"
        self.assertIn(example, self.texts["prompt"])
        self.assertIn(example, self.texts["unshown"])
        root = tempfile.mkdtemp(prefix="sp-ac1-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        server = f2_shell.server(root)
        missing = f2_shell.run(server, "show_to_llm(inspect.getdoc(sh), size=1000)")
        self.assertIn("NameError", missing["outcome"]["traceback"])
        code = example.replace("obj", "sh").replace("<bytes>", "1000")
        result = f2_shell.run(f2_shell.server(root), code)
        self.assertEqual(result["outcome"], {"kind": "ok"}, result)
        self.assertEqual(result["outputs"], [{"text": "🔵 [INFO] " + stub("sh")}])

    def test_the_variable_example_keeps_a_path_with_spaces_whole(self):
        example = "import shlex; sh(r'''pytest -q ''' + shlex.quote(path))"
        self.assertIn(example, self.texts["prompt"])
        root = Path(tempfile.mkdtemp(prefix="sp-ac1-")).resolve()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        (root / "two words *.txt").write_text("kept\n")
        server = f2_shell.server(str(root))
        code = 'path = "two words *.txt"\n' + example.replace(
            "sh(r'''pytest -q '''", "r = sh(r'''cat '''"
        )
        result = f2_shell.run(server, code)
        self.assertEqual(result["outcome"], {"kind": "ok"}, result)
        quoted = server.cell.namespace["r"]
        self.assertEqual((quoted.returncode, quoted.stdout), (0, "kept\n"))
        # Without the quoting bash splits the name: the case the example avoids.
        f2_shell.run(server, "bare = sh(r'''cat ''' + path)")
        self.assertNotEqual(server.cell.namespace["bare"].returncode, 0)

    def test_forbidden_fragments_are_gone(self):
        prompt = self.texts["prompt"]
        for fragment in ("Think and call a tool", '["', "level=", "job.output"):
            self.assertNotIn(fragment, prompt, fragment)
        self.assertEqual(LIMIT_VALUES.findall(prompt), [])
        # help() is named only as something that does not reach the model.
        self.assertEqual(prompt.count("help("), 2)
        self.assertIn("print, help(), stdout, stderr", prompt)
        self.assertIn("instead of help().", prompt)


if __name__ == "__main__":
    unittest.main()
