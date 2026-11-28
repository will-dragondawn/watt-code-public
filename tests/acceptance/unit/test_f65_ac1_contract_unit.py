"""F6.5 AC-1 (the part without a runtime): the contract and an answer with checkable citations.

The registered service's function list is compared with the sketch's fixed
texts; an answer whose evidence sits in two files cites both, and every cited
line range holds that evidence; what the files do not say comes back unanswered. With sections, no line outside
them reaches the provider and the citations are still whole-file line numbers.
The same checks through a real runtime and ``svc`` are in the target-DSH test.
"""

import asyncio
import subprocess
import sys
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "packages" / "semantic-service" / "tests"))
import environment  # noqa: E402

environment.enter()

import stack  # noqa: E402

QUESTION = "Which fixes were tried for test_parse_date?"
ABSENT = "Who approved the release?"
SCRIPT = {
    "answers": {QUESTION: "a timezone patch and a locale patch", ABSENT: ""},
    "needles": {QUESTION: ["timezone patch", "locale patch"]},
    "cite_all": True,
    "watch": ["OUTSIDE"],
}


class Contract(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.stack = stack.Stack(SCRIPT)
        cls.addClassCleanup(cls.stack.stop)

    def test_the_function_list_is_the_sketch_contract(self) -> None:
        tools, meta = asyncio.run(stack.mcp_http.list_tools(self.stack.address))
        self.assertEqual(
            meta[stack.mcp_http.SERVER_INFO_KEY],
            {
                "name": "semantic",
                "title": "Semantic reading",
                "version": "0.1.0",
                "description": "Answers questions about local text files by reading them with a language model.",
            },
        )
        self.assertEqual([tool["name"] for tool in tools], ["ask"])
        ask = tools[0]
        self.assertEqual(
            ask["description"],
            "Read the given files and answer one question about them, with citations. Use it when you need a conclusion and the answer is spread over the text or has no keyword to search for; use rg and read_file when you need the exact text.",
        )
        request = ask["inputSchema"]
        self.assertEqual(request["title"], "AskRequest")
        self.assertIs(request["additionalProperties"], False)
        self.assertEqual(request["required"], ["question", "files"])
        self.assertEqual(
            request["properties"],
            {
                "question": {
                    "type": "string",
                    "minLength": 1,
                    "title": "Question",
                    "description": "One question in plain language. Say what you want to know, not which words to look for.",
                },
                "files": {
                    "type": "array",
                    "items": {"$ref": "#/$defs/File"},
                    "minItems": 1,
                    "title": "Files",
                    "description": "The files to read.",
                },
            },
        )
        file, section = request["$defs"]["File"], request["$defs"]["Section"]
        self.assertIs(file["additionalProperties"], False)
        self.assertIs(section["additionalProperties"], False)
        self.assertEqual((file["required"], section["required"]), (["path"], ["line_start"]))  # fmt: skip
        self.assertEqual(
            file["properties"],
            {
                "path": {"type": "string", "title": "Path", "description": "Absolute path of an existing UTF-8 text file. Directories are not accepted."},
                "sections": {
                    "anyOf": [{"type": "array", "items": {"$ref": "#/$defs/Section"}}, {"type": "null"}],
                    "default": None,
                    "title": "Sections",
                    "description": "Read only these line ranges. Omit to read the whole file. A citation's line_start and line_end can be passed back here.",
                },
            },
        )  # fmt: skip
        self.assertEqual(
            section["properties"],
            {
                "line_start": {"type": "integer", "minimum": 1, "title": "Line Start", "description": "First line to read, 1-based."},
                "line_end": {
                    "anyOf": [{"type": "integer", "minimum": 1}, {"type": "null"}],
                    "default": None,
                    "title": "Line End",
                    "description": "Last line to read, inclusive. Omit to read to the end of the file.",
                },
            },
        )  # fmt: skip
        answer = ask["outputSchema"]
        self.assertEqual(answer["title"], "Answer")
        self.assertNotIn("additionalProperties", answer)
        self.assertEqual(answer["required"], ["status", "answer", "citations", "gaps"])
        self.assertEqual(
            answer["properties"]["status"],
            {
                "type": "string",
                "enum": ["answered", "partial", "unanswered"],
                "title": "Status",
                "description": "answered: fully supported by the files. partial: usable, but see gaps. unanswered: the files do not say.",
            },
        )
        self.assertEqual(answer["properties"]["answer"]["description"], "The conclusion; empty when unanswered.")  # fmt: skip
        self.assertEqual(
            answer["properties"]["citations"]["description"],
            "Where the answer comes from. Read those lines with read_file when you need the original wording.",
        )
        self.assertEqual(answer["properties"]["gaps"]["description"], "What could not be determined or could not be read.")  # fmt: skip
        citation = answer["$defs"]["Citation"]
        self.assertNotIn("additionalProperties", citation)
        self.assertEqual(
            citation["properties"],
            {
                "path": {"type": "string", "title": "Path", "description": "One of the paths you passed."},
                "line_start": {"type": "integer", "minimum": 1, "title": "Line Start", "description": "First line, 1-based, counted in the whole file."},
                "line_end": {"type": "integer", "minimum": 1, "title": "Line End", "description": "Last line, inclusive."},
            },
        )  # fmt: skip

    def test_an_unknown_field_is_refused(self) -> None:
        call = stack.mcp_http.call_tool(
            self.stack.address,
            "ask",
            {"question": "q", "files": [{"path": "/a"}], "mode": "locate"},
        )
        text = stack.error_text(asyncio.run(call))
        self.assertIn("mode", text)

    def test_a_bare_string_or_an_unknown_field_in_files_is_refused(self) -> None:
        for files in (["/a"], [{"path": "/a", "lines": [1, 2]}], [{"path": "/a", "sections": [{"line_start": 1, "end": 2}]}]):  # fmt: skip
            with self.subTest(files=files):
                call = stack.mcp_http.call_tool(self.stack.address, "ask", {"question": "q", "files": files})  # fmt: skip
                self.assertIn("invalid arguments: files.0", stack.error_text(asyncio.run(call)))  # fmt: skip

    def test_evidence_in_two_files_is_cited_in_both_and_holds(self) -> None:
        # A path with spaces and a long one: the path itself is the document's name.
        first = self.stack.write(
            "notes of monday.txt",
            stack.numbered(400, {120: "tried a timezone patch", 121: "the timezone patch broke DST"}),
        )  # fmt: skip
        deep = self.stack.root / ("d" * 60) / ("e" * 60)
        deep.mkdir(parents=True)
        second = str(deep / "later.log")
        Path(second).write_text(stack.numbered(300, {7: "then a locale patch"}))
        result = self.stack.ask(QUESTION, [second, first])
        self.assertIs(result["isError"], False)
        answer = result["structuredContent"]
        self.assertEqual(answer["status"], "answered")
        self.assertEqual(answer["answer"], "a timezone patch and a locale patch")
        self.assertEqual(result["content"][0]["text"], answer["answer"])
        self.assertEqual(answer["gaps"], [])
        # Sorted by path, then line; the two adjacent lines of one file are one range.
        self.assertEqual(
            answer["citations"],
            sorted(
                [
                    {"path": first, "line_start": 121, "line_end": 122},
                    {"path": second, "line_start": 8, "line_end": 8},
                ],
                key=lambda item: item["path"],
            ),
        )
        for citation in answer["citations"]:
            lines = Path(citation["path"]).read_text().splitlines()
            cited = "\n".join(lines[citation["line_start"] - 1 : citation["line_end"]])
            self.assertIn("patch", cited)
        line = self.stack.usage()[-1]
        self.assertEqual(
            (line["ending"], line["status"], line["files"], line["model"]),
            (
                "returned",
                "answered",
                [{"path": second, "sections": None}, {"path": first, "sections": None}],
                "fake-model-1",
            ),
        )
        self.assertEqual(line["total_bytes"], sum(Path(path).stat().st_size for path in (first, second)))  # fmt: skip
        self.assertEqual(line["attempts"], line["skim_calls"] + line["close_read_calls"] + line["merge_calls"])  # fmt: skip
        self.assertGreater(line["input_tokens"], 0)
        self.assertEqual(line["cache_read_tokens"], 7 * line["attempts"])

    def test_what_the_files_do_not_say_is_unanswered(self) -> None:
        path = self.stack.write("plain.txt", stack.numbered(50, {}))
        before = len(self.stack.usage())
        answer = self.stack.ask(ABSENT, [path])["structuredContent"]
        self.assertEqual((answer["status"], answer["answer"], answer["citations"]), ("unanswered", "", []))  # fmt: skip
        lines = self.stack.usage()[before:]
        self.assertEqual([line["status"] for line in lines], ["unanswered"])
        # A usage line holds no question, answer or content.
        self.assertEqual(
            sorted(lines[0]),
            sorted(
                ["v", "at", "ending", "status", "files", "total_bytes", "model", "chunks", "skim_calls",
                 "close_read_calls", "merge_calls", "attempts", "input_tokens", "cache_read_tokens",
                 "output_tokens", "wall_ms"]
            ),
        )  # fmt: skip

    def test_with_sections_only_the_selected_lines_are_read(self) -> None:
        # Evidence on the first and last line of the section, a marked line just
        # outside on each side: the two context lines must not reach over.
        marks = {
            98: "OUTSIDE two before", 99: "OUTSIDE just before", 100: "tried a timezone patch",
            199: "then a locale patch", 200: "OUTSIDE just after", 300: "OUTSIDE a locale patch",
        }  # fmt: skip
        text = stack.numbered(400, marks)
        path = self.stack.write("sections.txt", text)
        sent = len(self.stack.provider_log())
        answer = self.stack.ask(QUESTION, [(path, [[101, 200]])])["structuredContent"]
        self.assertEqual(answer["status"], "answered")
        # Line numbers of the whole file, all inside the section.
        self.assertEqual(
            answer["citations"],
            [
                {"path": path, "line_start": 101, "line_end": 101},
                {"path": path, "line_start": 200, "line_end": 200},
            ],
        )
        requests = self.stack.provider_log()[sent:]
        self.assertGreaterEqual(len(requests), 1)
        self.assertEqual([entry["seen"] for entry in requests], [[]] * len(requests))
        line = self.stack.usage()[-1]
        self.assertEqual(line["files"], [{"path": path, "sections": [[101, 200]]}])
        self.assertEqual(line["total_bytes"], len("".join(text.splitlines(True)[100:200])))  # fmt: skip
        # The whole file does send the lines outside: the check above can fail.
        sent = len(self.stack.provider_log())
        self.stack.ask(QUESTION, [path])
        self.assertIn(["OUTSIDE"], [entry["seen"] for entry in self.stack.provider_log()[sent:]])  # fmt: skip

        # A citation passed back as a section finds the same evidence.
        first = answer["citations"][0]
        again = self.stack.ask(QUESTION, [(path, [[first["line_start"], first["line_end"]]])])  # fmt: skip
        self.assertEqual(again["structuredContent"]["citations"], [first])
        self.assertEqual(again["structuredContent"]["status"], "answered")

        # The answer outside the section is not found.
        outside = self.stack.ask(QUESTION, [(path, [[120, 180]])])["structuredContent"]
        self.assertEqual((outside["status"], outside["answer"], outside["citations"]), ("unanswered", "", []))  # fmt: skip


class Startup(unittest.TestCase):
    def test_stdout_is_exactly_the_address_line(self) -> None:
        running = stack.Stack(SCRIPT)
        url = running.url
        self.assertRegex(url, r"^http://127\.0\.0\.1:\d+/mcp$")
        self.assertEqual(running.stop(), ("", ""))

    def test_a_stopped_service_fails_the_call(self) -> None:
        running = stack.Stack(SCRIPT)
        path = running.write("a.txt", "text\n")
        running.service.terminate()
        running.service.wait(timeout=10)
        self.addCleanup(running.stop)
        with self.assertRaises(Exception):
            running.ask(QUESTION, [path])

    def test_a_port_in_use_is_an_error_and_no_other_port_is_taken(self) -> None:
        running = stack.Stack(SCRIPT)
        self.addCleanup(running.stop)
        port = running.url.rsplit(":", 1)[1].split("/")[0]
        second = subprocess.run(
            [sys.executable, "-m", "semantic_service", "--dir", str(running.directory), "--port", port],
            capture_output=True, text=True, cwd=environment.PACKAGE, timeout=30,
        )  # fmt: skip
        self.assertEqual((second.returncode, second.stdout), (1, ""))
        self.assertIn(f"cannot listen on 127.0.0.1:{port}", second.stderr)


if __name__ == "__main__":
    unittest.main()
