"""F6.5 AC-2: bad input is refused before any content is read, with a text to act on.

The real service runs against the scripted provider. Path and size errors must
cost no model request; a provider that never answers is an error, not
"unanswered"; parts that could not be read make the answer partial.
"""

import asyncio
import contextlib
import io
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "packages" / "semantic-service" / "tests"))
import environment  # noqa: E402

environment.enter()

import stack  # noqa: E402
import uvicorn  # noqa: E402
from semantic_service import server  # noqa: E402
from semantic_service import settings as service_settings  # noqa: E402

QUESTION = "What is the needle value?"
SCRIPT = {"answers": {QUESTION: "the value is needle-42"}, "needles": {QUESTION: "needle-42"}}  # fmt: skip


class RefusedBeforeReading(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.stack = stack.Stack(SCRIPT, max_input_bytes=1024)
        cls.addClassCleanup(cls.stack.stop)
        cls.good = cls.stack.write("good.txt", "the needle-42 line\n")
        cls.long = cls.stack.write("long.txt", stack.numbered(200, {49: "the needle-42 line"}))  # fmt: skip

    def refused(self, files: list) -> str:
        before = len(self.stack.usage())
        text = stack.error_text(self.stack.ask(QUESTION, files))
        lines = self.stack.usage()[before:]
        self.assertEqual(len(lines), 1)
        self.assertEqual(
            (lines[0]["ending"], lines[0]["status"], lines[0]["attempts"]),
            ("error", None, 0),
        )
        self.assertEqual(lines[0]["input_tokens"] + lines[0]["output_tokens"], 0)
        return text

    def test_each_path_problem_names_the_item(self) -> None:
        root = self.stack.root
        binary = root / "image.png"
        binary.write_bytes(b"\x89PNG\xff\xfe")
        secret = root / "secret.txt"
        secret.write_text("x")
        secret.chmod(0)
        (root / "empty.txt").write_text("")
        link = root / "link.txt"
        link.symlink_to(self.good)
        cases = [
            (["notes.txt"], "files[0].path is not an absolute path: notes.txt"),
            ([self.good, self.good, "notes.txt"], "files[1].path repeats files[0].path: " + self.good),
            ([f"{root}/missing.txt"], f"files[0].path does not exist: {root}/missing.txt"),
            ([self.good, str(root)], f"files[1].path is not a regular file: {root}"),
            ([str(binary)], f"files[0].path is not valid UTF-8: {binary}"),
            ([(str(binary), [[1, 1]])], f"files[0].path is not valid UTF-8: {binary}"),
            ([self.good, str(secret)], f"files[1].path cannot be read: {secret}"),
            ([self.good, str(link)], f"files[1].path repeats files[0].path: {link}"),
            ([f"{root}/empty.txt"], "nothing to read: the files or the selected sections are empty"),
            ([(f"{root}/empty.txt", [[1, None]])], "nothing to read: the files or the selected sections are empty"),
            ([self.good, (self.long, [[3, 9], [120, 80]])], "files[1].sections[1] ends before it starts: 120-80"),
            ([(self.long, [[1, 2], [201, None]])], f"files[0].sections[1] starts at line 201, but the file has 200 lines: {self.long}"),
        ]  # fmt: skip
        for files, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(self.refused(files), expected)
        self.assertEqual(self.stack.provider_log(), [])

    def test_the_limit_comes_from_the_config_and_no_content_is_read(self) -> None:
        # Mode 000: reading it would be a different error, so the size alone refused it.
        big = self.stack.root / "big.txt"
        big.write_text("x" * 2000)
        big.chmod(0)
        self.assertFalse(os.access(big, os.R_OK))
        self.assertEqual(
            self.refused([self.good, str(big)]),
            f"the selected text totals {2000 + len('the needle-42 line') + 1} bytes, over the 1024-byte limit; pass sections to read part of a file",
        )
        self.assertEqual(self.stack.provider_log(), [])

    def test_the_limit_counts_what_the_sections_select(self) -> None:
        # 200 lines of 18 bytes (one of 19): the first 100 are over the limit.
        self.assertEqual(
            self.refused([self.good, (self.long, [[1, 100]])]),
            f"the selected text totals {19 + 100 * 18 + 1} bytes, over the 1024-byte limit; pass sections to read part of a file",
        )
        self.assertEqual(self.stack.provider_log(), [])

    def test_the_default_limit_is_10_mib(self) -> None:
        directory = self.stack.root / "defaults"
        directory.mkdir()
        (directory / "config.toml").write_text(
            stack.toml({"base_url": "http://127.0.0.1:1", "model": "m", "api_key": "k", "context_window": 40_000})
        )  # fmt: skip
        self.assertEqual(service_settings.load(directory).max_input_bytes, 10 * 1024 * 1024)  # fmt: skip


class Sections(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.stack = stack.Stack(SCRIPT, max_input_bytes=1024)
        cls.addClassCleanup(cls.stack.stop)
        cls.long = cls.stack.write("long.txt", stack.numbered(200, {49: "the needle-42 line"}))  # fmt: skip

    def asked(self, sections: list) -> tuple[dict, int]:
        result = self.stack.ask(QUESTION, [(self.long, sections)])
        self.assertIs(result["isError"], False, result)
        return result["structuredContent"], self.stack.usage()[-1]["total_bytes"]

    def test_a_file_over_the_limit_is_answered_from_a_section_within_it(self) -> None:
        answer, selected = self.asked([[45, 55]])
        self.assertEqual(answer["status"], "answered")
        self.assertEqual(answer["citations"], [{"path": self.long, "line_start": 50, "line_end": 50}])  # fmt: skip
        self.assertEqual(selected, 11 * 18 + 1)

    def test_an_end_past_the_last_line_reads_to_the_end(self) -> None:
        for sections in ([[190, 9999]], [[190, None]]):
            with self.subTest(sections=sections):
                answer, selected = self.asked(sections)
                self.assertEqual(answer["status"], "unanswered")
                self.assertEqual(selected, 11 * 18)

    def test_overlapping_and_adjacent_sections_are_one(self) -> None:
        one = self.asked([[45, 55]])
        self.assertEqual(self.asked([[45, 50], [48, 55]]), one)
        self.assertEqual(self.asked([[51, 55], [45, 50]]), one)


class ProviderFailures(unittest.TestCase):
    def run_with(self, rules: list[dict], marks: dict[int, str], lines: int = 9000):
        running = stack.Stack({**SCRIPT, "rules": rules})
        self.addCleanup(running.stop)
        path = running.write("doc.txt", stack.numbered(lines, marks))
        result = running.ask(QUESTION, [path])
        return running, result, running.usage()[-1]

    def test_a_provider_that_never_answers_is_an_error(self) -> None:
        running, result, line = self.run_with(
            [{"status": 500, "body": "upstream exploded"}], {3: "needle-42"}, lines=20
        )
        self.assertEqual(
            stack.error_text(result),
            "the model provider returned no usable response; nothing was answered",
        )
        self.assertEqual((line["ending"], line["status"]), ("error", None))
        self.assertEqual(line["attempts"], len(running.provider_log()))
        self.assertGreater(line["attempts"], 1)

    def test_a_provider_that_reports_no_usage_still_answers(self) -> None:
        running = stack.Stack({**SCRIPT, "usage": False})
        self.addCleanup(running.stop)
        path = running.write("doc.txt", stack.numbered(20, {3: "needle-42"}))
        answer = running.ask(QUESTION, [path])["structuredContent"]
        self.assertEqual((answer["status"], answer["answer"]), ("answered", "the value is needle-42"))  # fmt: skip
        line = running.usage()[-1]
        self.assertEqual((line["ending"], line["attempts"], line["input_tokens"]), ("returned", 1, 0))  # fmt: skip

    def test_all_parts_but_one_unread_and_nothing_found_is_partial(self) -> None:
        _, result, line = self.run_with(
            [{"kind": "skim", "lacks": "KEEP-THIS-PART", "status": 429}],
            {2: "KEEP-THIS-PART"},
        )
        parts = line["chunks"]
        self.assertGreaterEqual(parts, 5)
        answer = result["structuredContent"]
        self.assertEqual((answer["status"], answer["answer"], answer["citations"]), ("partial", "", []))  # fmt: skip
        self.assertIn(
            f"{parts - 1} of {parts} parts of the files could not be read; the answer may be incomplete",
            answer["gaps"],
        )
        self.assertEqual((line["ending"], line["status"]), ("returned", "partial"))

    def test_one_part_unread_and_the_rest_answering_is_partial(self) -> None:
        _, result, line = self.run_with(
            [{"kind": "skim", "contains": "DROP-THIS-PART", "status": 429}],
            {2: "DROP-THIS-PART", 8000: "the needle-42 line"},
        )
        answer = result["structuredContent"]
        self.assertEqual((answer["status"], answer["answer"]), ("partial", "the value is needle-42"))  # fmt: skip
        self.assertEqual(
            answer["gaps"],
            [f"1 of {line['chunks']} parts of the files could not be read; the answer may be incomplete"],
        )  # fmt: skip
        self.assertEqual(answer["citations"][0]["line_start"], 8001)


class InProcess(unittest.TestCase):
    """The service runs in this process, so that its internals can be replaced."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        (self.directory / "config.toml").write_text(
            stack.toml({"base_url": "http://127.0.0.1:1", "model": "m", "api_key": stack.KEY, "context_window": 40_000})
        )  # fmt: skip
        self.doc = str(self.directory / "doc.txt")
        Path(self.doc).write_text("some text\nmore text\n")

    def ask(self, files: list) -> dict:
        loaded = service_settings.load(self.directory)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"

        async def scenario() -> dict:
            running = uvicorn.Server(
                uvicorn.Config(server.build(loaded, None), log_level="warning")
            )
            serving = asyncio.create_task(running.serve(sockets=[listener]))
            while not running.started:
                await asyncio.sleep(0.01)
            relay = stack.Relay({"semantic": url})
            try:
                return await stack.mcp_http.call_tool(
                    relay.address("semantic"), "ask", {"question": QUESTION, "files": [stack.file(item) for item in files]}
                )  # fmt: skip
            finally:
                relay.stop()
                running.should_exit = True
                await serving

        return asyncio.run(scenario())

    def test_an_internal_error_reaches_the_caller_as_one_fixed_sentence(self) -> None:
        log = io.StringIO()
        failure = RuntimeError("the detail that must stay inside")
        with (
            mock.patch.object(server, "run_read", side_effect=failure),
            contextlib.redirect_stderr(log),
        ):
            result = self.ask([self.doc])
        self.assertEqual(
            stack.error_text(result),
            "internal error in the semantic service; see its log",
        )
        self.assertIn("RuntimeError: the detail that must stay inside", log.getvalue())
        line = (self.directory / "usage.jsonl").read_text()
        self.assertIn('"ending": "error"', line)
        self.assertNotIn("detail", line)

    def test_a_file_read_by_sections_has_its_own_size_limit(self) -> None:
        self.assertEqual(server.MAX_FILE_BYTES, 256 * 1024 * 1024)
        # Mode 000: the size alone refuses it, before any content is read.
        Path(self.doc).chmod(0)
        with (
            mock.patch.object(server, "MAX_FILE_BYTES", 19),
            mock.patch.object(server, "run_read", side_effect=AssertionError),
        ):
            result = self.ask([(self.doc, [[1, 1]])])
        self.assertEqual(
            stack.error_text(result),
            f"files[0] is 20 bytes, over the 19-byte limit for a file read by sections: {self.doc}",
        )
        # The limit is for files read by sections only.
        with mock.patch.object(server, "MAX_FILE_BYTES", 19):
            whole = stack.error_text(self.ask([self.doc]))
        self.assertEqual(whole, f"files[0].path cannot be read: {self.doc}")


if __name__ == "__main__":
    unittest.main()
