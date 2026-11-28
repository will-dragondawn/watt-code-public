"""F6.5 (semantic-service) AC-1, AC-3, AC-4 and AC-6 on the target DSH.

The scenarios live in the F6.1 helper (helpers/f61-target-dsh.mts): the real
host and preset plugins, a real runtime, the target's MockAdapter as the model.
The service is the real one (``python -m semantic_service`` on its own
environment) with the scripted provider of its offline tests behind it; this
file starts both and tells the helper where they are. The browser walk and the
real-model walk are manual, recorded on the acceptance task.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_f61_target_dsh as f61  # noqa: E402

ROOT = f61.ROOT
PACKAGE = ROOT / "packages" / "semantic-service"
sys.path.insert(0, str(PACKAGE / "tests"))

import environment  # noqa: E402

INFO = f61.INFO
KEY = "sk-CREDENTIAL-SENTINEL-7f3a"
FIXES = "Which fixes were tried for test_parse_date?"
ABSENT = "Who approved the release?"
NEEDLE = "What is the needle value?"
SKETCH = (
    ROOT / "tests" / "acceptance" / "sketches" / "semantic-service.md"
).read_text()
PARAGRAPH = re.search(
    r"```\n(When you need a conclusion from those cycles.*?)\n```", SKETCH, re.S
).group(1)
# svc.help renders a generated type the way F6.1 does (descriptions first, the
# limits it carries after them); the names, types and descriptions are the sketch's.
HELP = '''# from svc.semantic import ask, AskRequest, Answer
async def ask(request: AskRequest) -> Answer:
    """Read the given files and answer one question about them, with citations. Use it when you need a conclusion and the answer is spread over the text or has no keyword to search for; use rg and read_file when you need the exact text."""

class AskRequest(BaseModel):
    question: str = Field(description="One question in plain language. Say what you want to know, not which words to look for.", min_length=1)
    files: list[File] = Field(description="The files to read.")

class Answer(BaseModel):
    status: Literal['answered', 'partial', 'unanswered'] = Field(description="answered: fully supported by the files. partial: usable, but see gaps. unanswered: the files do not say.")
    answer: str = Field(description="The conclusion; empty when unanswered.")
    citations: list[Citation] = Field(description="Where the answer comes from. Read those lines with read_file when you need the original wording.")
    gaps: list[str] = Field(description="What could not be determined or could not be read.")

class File(BaseModel):
    path: str = Field(description="Absolute path of an existing UTF-8 text file. Directories are not accepted.")
    sections: list[Section] | None = Field(description="Read only these line ranges. Omit to read the whole file. A citation's line_start and line_end can be passed back here.")

class Citation(BaseModel):
    path: str = Field(description="One of the paths you passed.")
    line_start: int = Field(description="First line, 1-based, counted in the whole file.", ge=1)
    line_end: int = Field(description="Last line, inclusive.", ge=1)

class Section(BaseModel):
    line_start: int = Field(description="First line to read, 1-based.", ge=1)
    line_end: int | None = Field(description="Last line to read, inclusive. Omit to read to the end of the file.")'''


def skip_reason() -> "str | None":
    return f61.skip_reason() or environment.missing()


def numbered(lines: int, marks: dict[int, str]) -> str:
    rows = [f"filler line {index:05d}" for index in range(lines)]
    for index, text in marks.items():
        rows[index] = text
    return "\n".join(rows) + "\n"


def start(command: list[str]) -> tuple[subprocess.Popen, str]:
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=PACKAGE
    )
    line = process.stdout.readline().strip()
    if not line:
        raise RuntimeError(f"{command[-1]} did not start: {process.stderr.read()}")
    return process, line


def run(name: str, script: dict, files: dict[str, str], **config: object) -> dict:
    """One scenario against a fresh service; the result plus what the service side saw."""
    python = str(environment.python())
    root = Path(tempfile.mkdtemp(prefix="f65-")).resolve()
    processes = []
    try:
        (root / "script.json").write_text(json.dumps(script))
        provider, provider_url = start(
            [python, str(PACKAGE / "tests" / "fake_provider.py"), str(root / "script.json")]
        )  # fmt: skip
        processes.append(provider)
        directory = root / "service"
        directory.mkdir()
        values = {
            "base_url": provider_url,
            "model": "configured-model",
            "api_key": KEY,
            "context_window": 40_000,
            **config,
        }
        (directory / "config.toml").write_text(
            "".join(f"{key} = {json.dumps(value)}\n" for key, value in values.items())
        )
        service, url = start(
            [python, "-m", "semantic_service", "--dir", str(directory), "--port", "0"]
        )
        processes.append(service)
        for file_name, text in files.items():
            (root / file_name).write_text(text)
        os.environ.update(
            F65_URL=url, F65_PID=str(service.pid), F65_ROOT=str(root), F65_SECRET=KEY
        )
        result = f61.run(name)
        with urllib.request.urlopen(provider_url + "/log") as response:
            result["provider"] = json.load(response)
        usage = directory / "usage.jsonl"
        result["usage"] = [json.loads(line) for line in usage.read_text().splitlines()]
        result["root"] = str(root)
        if service.poll() is None:
            service.terminate()
        result["service_output"] = list(service.communicate(timeout=10))
        return result
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
        shutil.rmtree(root, ignore_errors=True)


def value(text: str):
    """The Python literal a cell showed."""
    return eval(text.removeprefix(INFO), {"__builtins__": {}})  # noqa: S307


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F65Ac1Ask(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        marks = {
            98: "OUTSIDE two before", 99: "OUTSIDE just before", 100: "tried a timezone patch",
            199: "then a locale patch", 200: "OUTSIDE just after", 300: "OUTSIDE a locale patch",
        }  # fmt: skip
        cls.r = run(
            "semantic",
            {
                "answers": {FIXES: "a timezone patch and a locale patch", ABSENT: ""},
                "needles": {FIXES: ["timezone patch", "locale patch"]},
                "cite_all": True,
                "watch": ["OUTSIDE"],
            },
            {
                "notes of monday.txt": numbered(
                    400, {120: "tried a timezone patch", 121: "the timezone patch broke DST"}
                ),
                "later.log": numbered(300, {7: "then a locale patch"}),
                "sections.txt": numbered(400, marks),
            },
        )  # fmt: skip
        cls.tools = cls.r["tools"]

    def test_registering_scans_the_service(self):
        (added,) = self.r["added"]
        self.assertTrue(added["ok"], added)
        scan = added["value"]["services"][0]["scan"]
        self.assertEqual(
            (scan["ok"], scan["functions"], scan["title"], scan["version"]),
            (True, 1, "Semantic reading", "0.1.0"),
        )

    def test_an_answer_is_an_instance_with_citations_in_both_files(self):
        self.assertEqual(
            value(self.tools[0]),
            [
                True, True, "answered", "a timezone patch and a locale patch",
                [("later.log", 8, 8), ("notes of monday.txt", 121, 122)], [],
            ],
        )  # fmt: skip

    def test_every_cited_range_read_with_read_file_holds_the_evidence(self):
        self.assertEqual(value(self.tools[1]), [True, True])

    def test_help_shows_the_sketch_contract(self):
        self.assertEqual(self.tools[2], INFO + HELP)

    def test_what_the_files_do_not_say_is_unanswered(self):
        self.assertEqual(value(self.tools[3]), ["unanswered", "", []])

    def test_sections_keep_whole_file_line_numbers_and_a_citation_can_be_passed_back(
        self,
    ):
        self.assertEqual(
            value(self.tools[4]),
            [
                "answered",
                [("sections.txt", 101, 101), ("sections.txt", 200, 200)],
                [("sections.txt", 101, 101)],
                "unanswered",
                "",
            ],
        )

    def test_no_line_outside_a_section_reaches_the_provider(self):
        # The three asks with sections are the last requests the provider got.
        with_sections = [
            line for line in self.r["usage"] if line["files"][0]["sections"]
        ]
        self.assertEqual(len(with_sections), 3)
        sent = sum(line["attempts"] for line in with_sections)
        self.assertGreaterEqual(sent, 3)
        self.assertEqual([entry["seen"] for entry in self.r["provider"][-sent:]], [[]] * sent)  # fmt: skip

    def test_a_refused_request_is_a_tool_error_with_the_fixed_text(self):
        self.assertEqual(
            self.tools[5],
            "svc.ToolError: semantic.ask: files[0].path is not an absolute path: notes.txt",
        )

    def test_a_call_fails_once_the_service_is_stopped(self):
        self.assertTrue(self.tools[6].startswith("svc.ToolError: semantic.ask: "), self.tools[6])  # fmt: skip

    def test_a_new_runtime_cannot_import_a_service_that_is_not_running(self):
        (service,) = self.r["rescanned"]
        self.assertFalse(service["scan"]["ok"])
        self.assertIn("ModuleNotFoundError", self.tools[7])
        self.assertIn("svc.semantic", self.tools[7])

    def test_the_prompt_ends_with_the_paragraph_and_the_tools_are_four(self):
        # AC-6: what the model is actually sent.
        self.assertTrue(self.r["system"].endswith("\n" + PARAGRAPH))
        self.assertEqual(self.r["system"].count("svc.semantic"), 2)
        self.assertEqual(
            self.r["toolNames"], ["complete", "execute_code", "give_up", "wait"]
        )


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F65Ac3Cancel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run(
            "semanticcancel",
            {
                "answers": {NEEDLE: "the value is needle-42"},
                "needles": {NEEDLE: "needle-42"},
                "delay": 1.0,
            },
            {"big.txt": numbered(70_000, {69_000: "needle-42"})},
            context_window=32_000,
        )
        cls.tools = cls.r["tools"]

    def bursts(self) -> list[list[dict]]:
        """The provider's requests, grouped by the ask they belong to (asks are 8 s apart)."""
        groups: list[list[dict]] = []
        for entry in self.r["provider"]:
            if not groups or entry["arrived"] - groups[-1][-1]["arrived"] > 5:
                groups.append([])
            groups[-1].append(entry)
        return groups

    def test_the_four_ways_to_stop_a_call_look_the_same_to_the_service(self):
        # wait_for, the direct limit (2 s here for 60), a background timeout; then one that runs to its end.
        self.assertEqual(
            [(line["ending"], line["status"]) for line in self.r["usage"]],
            [("disconnected", None)] * 3 + [("returned", "answered")],
        )

    def test_what_the_model_sees_for_each(self):
        self.assertEqual(value(self.tools[0]), ["wait_for", 2])
        self.assertEqual(
            self.tools[2],
            "svc.ToolError: semantic.ask: no result within 2 seconds. "
            "The call was cancelled; whether the service finished it is unknown. "
            "Run a call this slow with svc_bg(...) and then the wait tool.",
        )
        self.assertEqual(
            value(self.tools[7]), ["TimeoutError", "answered", "the value is needle-42", True]
        )  # fmt: skip

    def test_no_request_reaches_the_provider_three_seconds_after_a_stop(self):
        bursts = self.bursts()
        self.assertEqual(len(bursts), 4)
        for burst in bursts[:3]:
            # Stopped 2 s after its first request: nothing arrives after 2 + 3.
            self.assertLess(burst[-1]["arrived"] - burst[0]["arrived"], 5)
            in_flight = [entry for entry in burst if entry["answered"] is None]
            self.assertGreater(len(in_flight), 0)
            for entry in in_flight:
                self.assertIsNotNone(entry["disconnected"])
        self.assertEqual([e for e in bursts[3] if e["answered"] is None], [])

    def test_each_usage_line_counts_only_its_own_requests(self):
        for line, burst in zip(self.r["usage"], self.bursts()):
            answered = [entry for entry in burst if entry["answered"] is not None]
            self.assertEqual(line["attempts"], len(burst))
            self.assertEqual(line["input_tokens"], sum(e["prompt_tokens"] for e in answered))  # fmt: skip

    def test_a_background_call_without_a_timeout_outlives_the_direct_limit(self):
        self.assertGreater(self.r["usage"][3]["wall_ms"], 2000)


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F65Ac4Secret(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run(
            "semanticsecret",
            {
                "answers": {NEEDLE: "the value is needle-42"},
                "needles": {NEEDLE: "needle-42"},
                "delay": 0.3,
            },
            {
                "plain.txt": "the needle-42 line\n",
                "big.txt": numbered(70_000, {69_000: "needle-42"}),
            },
            context_window=32_000,
        )

    def test_the_provider_got_the_key_so_the_scan_is_not_vacuous(self):
        self.assertGreater(len(self.r["provider"]), 0)
        self.assertEqual({e["authorization"] for e in self.r["provider"]}, {f"Bearer {KEY}"})  # fmt: skip

    def test_the_three_asks_happened(self):
        self.assertEqual(
            [line["ending"] for line in self.r["usage"]],
            ["returned", "error", "disconnected"],
        )
        self.assertEqual(self.r["tools"][2], f"{INFO}cancelled")

    def test_the_key_is_nowhere_on_the_runtimes_side(self):
        # The runtime's files, its manifest, the registry, the session's events and
        # every model request, which carry r, the error text, the environment and argv.
        self.assertEqual(self.r["secretIn"], [])
        self.assertIn("runtime.jsonl", self.r["files"])
        for text in self.r["tools"]:
            self.assertNotIn(KEY, text)
        self.assertIn("PATH", self.r["tools"][3])

    def test_the_key_is_not_in_what_the_service_wrote(self):
        self.assertNotIn(KEY, json.dumps(self.r["usage"]))
        for text in self.r["service_output"]:
            self.assertNotIn(KEY, text)


if __name__ == "__main__":
    unittest.main()
