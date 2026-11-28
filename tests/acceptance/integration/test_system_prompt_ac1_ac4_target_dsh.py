"""system-prompt AC-1/AC-4 target-DSH: the real request carries the sketch's prompt; a print gets the fixed hint.

Invariant 1 rejection test: what a cell prints must not reach the model along
with the hint.
"""

import json
import re
import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit" / "helpers"))
import f63_texts  # noqa: E402

SKETCH = (
    f15_env.ROOT / "tests" / "acceptance" / "sketches" / "system-prompt.md"
).read_text()
_START = SKETCH.index("````text\n") + len("````text\n")
# service-background-calls rewrote six lines of it and added the svc_bg entry.
PROMPT = f63_texts.apply(SKETCH[_START : SKETCH.index("\n````", _START)])
# service-use adds one paragraph to the FUNCTIONS section (pinned by
# test_f61_ac6_prompt_unit.py); it is cut out before comparing.
SVC = re.search(
    r"```\n(svc\nServices registered.*?)\n```",
    (f15_env.ROOT / "tests" / "acceptance" / "sketches" / "service-use.md").read_text(),
    re.S,
).group(1)
# service-relay adds the SESSION_ID line after svc_bg (pinned by test_service_relay_ac4_session_unit.py).
SESSION_LINE = re.search(
    r"## system prompt.*?```\n(SESSION_ID: .*?)\n```",
    (
        f15_env.ROOT / "tests" / "acceptance" / "sketches" / "service-relay.md"
    ).read_text(),
    re.S,
).group(1)
# image-context adds the image_to_llm entry after edit_file (pinned by test_image_context_ac4_layout_unit.py).
IMAGE_TO_LLM = re.search(
    r'IMAGE_TO_LLM_DOC = """\\\n(.*?)"""',
    (
        f15_env.ROOT / "tests" / "acceptance" / "sketches" / "image-context.md"
    ).read_text(),
    re.S,
).group(1)
SENTINEL = "sp-sentinel-7c41d9"
# Two 1512-byte items and a newline against the 2048-byte result limit.
CUT = "[truncated by execute_code: 2048 of 3025 bytes]"
LIMIT_VALUES = re.compile(
    r"\b(?:2048|8192|32768|131072|262144|524288)\b"
    r"|\b(?:2|8|32|128|256|512)\s?(?:KB|KiB|kB)\b"
)


def table_text(label: str) -> str:
    row = next(line for line in SKETCH.splitlines() if line.startswith(f"| {label}"))
    return re.search(r"\| `([^`]+)`", row[len(label) :]).group(1)


UNSHOWN_TEXT = table_text("未显示提示 `UNSHOWN_TEXT`（`finalize.ts`）")
CODE_DESCRIPTION = table_text("`execute_code` 的 `code` 参数说明")


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class SystemPromptAc1Ac4TargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f15_env.run_scenario("sp-unshown")
        cls.request = json.loads(cls.r["firstRequest"])

    def test_the_request_carries_the_sketch_prompt(self):
        self.assertTrue(
            any(
                PROMPT
                in text.replace(
                    "\n\n" + SVC + "\n\n" + f63_texts.SVC_BG + "\n\n" + SESSION_LINE, ""
                ).replace("\n\n" + IMAGE_TO_LLM, "")
                for text in strings(self.request)
            )
        )

    def test_the_code_parameter_description(self):
        (tool,) = [tool for tool in self.r["tools"] if tool["name"] == "execute_code"]
        self.assertIn(CODE_DESCRIPTION, list(strings(tool)))

    def test_forbidden_fragments_are_not_in_the_prompt_or_tool_texts(self):
        # Only the watt-code prompt section and the tools' descriptions: the
        # serialized schema itself contains `"required":["code"]`.
        visible = [PROMPT, *strings(self.r["tools"])]
        for text in visible:
            for fragment in ("Think and call a tool", '["', "level=", "job.output"):
                self.assertNotIn(fragment, text)
            self.assertEqual(LIMIT_VALUES.findall(text), [])

    def test_a_print_gets_the_hint_and_its_text_never_reaches_the_model(self):
        self.assertEqual(self.r["printed"], UNSHOWN_TEXT)
        for name in ("printed", "over", "doc"):
            self.assertNotIn(SENTINEL, self.r[name], name)
        # The sentinel is in the requests only as the model's own code (twice
        # per later request it appears in), never as a result.
        requests = json.loads(self.r["allRequests"])
        results = [text for text in strings(requests) if UNSHOWN_TEXT in text]
        self.assertTrue(results)
        for text in results:
            self.assertNotIn(SENTINEL, text.replace(PROMPT, ""))

    def test_the_hint_follows_the_truncation_line_outside_the_limit(self):
        self.assertEqual(
            self.r["over"].split("\n"),
            [
                "🔵 [INFO] " + "a" * 1500,
                "🔵 [INFO] " + "b" * 523,
                CUT,
                UNSHOWN_TEXT,
            ],
        )

    def test_getdoc_shows_the_stub_without_a_hint(self):
        start = PROMPT.index("\nsh(") + 1
        stub = PROMPT[start : PROMPT.index("\n\n", start)]
        self.assertEqual(self.r["doc"], "🔵 [INFO] " + stub)


if __name__ == "__main__":
    unittest.main()
