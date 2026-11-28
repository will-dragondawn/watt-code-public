"""The path without a skim: everything fits one close read.

Not from Watt v2. When one close read can hold all the selected text the
pipeline skips the skim (baseline trial 1), which is the usual case for a
swapped-out file. These tests hold that path to what the moved tests held it to
while it still went through a skim: citations the program mapped and checked, a
repair after an invalid citation, and the result when the text does not say.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import environment  # noqa: E402

environment.enter()

from fake_model import FakeStructured  # noqa: E402
from semantic_service.reading.concurrency import (  # noqa: E402
    ModelRateLimited,
    RetryPolicy,
)
from semantic_service.reading.config import Settings, chunk_bytes_for  # noqa: E402
from semantic_service.reading.documents import Span  # noqa: E402
from semantic_service.reading.pipeline import run_read  # noqa: E402
from semantic_service.reading.request import (  # noqa: E402
    DocumentRef,
    Question,
    ReadRequest,
)

QUESTION = "What is the needle value?"
NEEDLE = "needle-value-42"


def numbered(lines: int, marks: dict[int, str]) -> str:
    rows = [f"filler line {index:04d}" for index in range(lines)]
    for index, text in marks.items():
        rows[index] = text
    return "\n".join(rows) + "\n"


class SingleRead(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def read(self, documents: dict[str, str], fake: FakeStructured, **options):
        refs = []
        for name, text in documents.items():
            path = self.root / name
            path.write_text(text, encoding="utf-8")
            refs.append(DocumentRef(name=name, path=path, size_bytes=path.stat().st_size))  # fmt: skip
        request = ReadRequest(
            documents=tuple(refs),
            questions=(Question(question_id="q1", text=QUESTION, kind="explain"),),
        )
        settings = Settings(
            base_url="http://provider.invalid",
            model="test-model",
            api_key="test-key",
            context_window=40_000,
        )

        async def no_sleep(delay: float) -> None:
            pass

        result = asyncio.run(
            run_read(
                request,
                settings,
                call_structured=fake,
                retry_policy=RetryPolicy(max_attempts=3),
                sleep=no_sleep,
                **options,
            )
        )
        # The path under test: no skim, one close read.
        self.assertEqual(result.metrics.skim_calls, 0)
        self.assertEqual([call["kind"] for call in fake.calls if call["kind"] == "skim"], [])  # fmt: skip
        return result

    def fake(self, **options) -> FakeStructured:
        return FakeStructured(
            answers={QUESTION: f"the value is {NEEDLE}"},
            needles={QUESTION: NEEDLE},
            **options,
        )

    def test_the_citation_is_the_exact_bytes_of_the_cited_line(self) -> None:
        text = numbered(900, {750: f"filler {NEEDLE}"})
        result = self.read({"doc": text}, self.fake())
        answer = result.questions[0]
        self.assertEqual(answer.status, "answered")
        self.assertIn(NEEDLE, answer.answer)
        self.assertEqual(len(answer.citations), 1)
        citation = answer.citations[0]
        self.assertEqual((citation.document, citation.line_start, citation.line_end), ("doc", 751, 751))  # fmt: skip
        self.assertEqual(
            text.encode()[citation.start_byte : citation.end_byte].decode(),
            f"filler {NEEDLE}\n",
        )
        self.assertEqual((result.metrics.chunks, result.metrics.close_read_calls), (1, 1))  # fmt: skip
        self.assertEqual(result.metrics.abandoned, [])

    def test_several_files_in_one_read_are_each_cited_by_their_own_lines(self) -> None:
        documents = {
            "a.txt": numbered(300, {40: f"first {NEEDLE}"}),
            "b.txt": numbered(200, {150: f"second {NEEDLE}"}),
        }
        result = self.read(documents, self.fake(cite_all=True))
        answer = result.questions[0]
        self.assertEqual(answer.status, "answered")
        self.assertEqual(
            sorted((c.document, c.line_start, c.line_end) for c in answer.citations),
            [("a.txt", 41, 41), ("b.txt", 151, 151)],
        )
        self.assertEqual((result.metrics.chunks, result.metrics.close_read_calls), (2, 1))  # fmt: skip

    def test_an_invalid_citation_is_repaired_once_and_then_answers(self) -> None:
        text = numbered(200, {120: f"filler {NEEDLE}"})
        result = self.read({"doc": text}, self.fake(bad_citation=1))
        answer = result.questions[0]
        self.assertEqual(answer.status, "answered")
        self.assertEqual([(c.line_start, c.line_end) for c in answer.citations], [(121, 121)])  # fmt: skip
        # The first attempt and its one repair.
        self.assertEqual(result.metrics.attempts, 2)

    def test_citations_that_stay_invalid_give_no_answer_and_a_recorded_failure(self) -> None:  # fmt: skip
        text = numbered(200, {120: f"filler {NEEDLE}"})
        result = self.read({"doc": text}, self.fake(bad_citation=True))
        answer = result.questions[0]
        self.assertNotEqual(answer.status, "answered")
        self.assertEqual(answer.citations, ())
        self.assertEqual([item["stage"] for item in result.metrics.abandoned], ["close-read"])  # fmt: skip

    def test_what_the_text_does_not_say_is_unanswered(self) -> None:
        result = self.read({"doc": numbered(300, {})}, self.fake())
        answer = result.questions[0]
        self.assertEqual((answer.status, answer.answer, answer.citations), ("unanswered", "", ()))  # fmt: skip
        self.assertEqual(result.metrics.abandoned, [])

    def test_a_section_is_read_without_a_skim_and_cited_by_whole_file_lines(self) -> None:  # fmt: skip
        text = numbered(900, {100: f"outside {NEEDLE}", 750: f"filler {NEEDLE}"})
        lines = text.encode().splitlines(keepends=True)
        start = sum(len(line) for line in lines[:700])
        end = sum(len(line) for line in lines[:800])
        fake = self.fake(cite_all=True)
        result = self.read({"doc": text}, fake, sections={"doc": [Span("doc", start, end)]})  # fmt: skip
        answer = result.questions[0]
        self.assertEqual(answer.status, "answered")
        self.assertEqual([(c.line_start, c.line_end) for c in answer.citations], [(751, 751)])  # fmt: skip

    def test_the_bytes_the_caller_read_are_what_is_read_and_cited(self) -> None:
        # The file changes, at the same length, after the caller read it and
        # computed the section: line 2 was selected, and line 2 as it was is
        # read; the check at the end sees that the file is no longer those bytes.
        before = f"aaaa\n{NEEDLE}\nbbbb\n"
        after = f"{NEEDLE}\naaaa\nbbbb\n"
        start = len("aaaa\n")
        fake = self.fake(cite_all=True)
        result = self.read(
            {"doc": after},
            fake,
            sections={"doc": [Span("doc", start, start + len(NEEDLE) + 1)]},
            contents={"doc": before.encode()},
        )
        answer = result.questions[0]
        # Read again, line 2 would be "aaaa" and nothing would be found.
        self.assertIn(NEEDLE, answer.answer)
        # A citation into a file that changed is not given.
        self.assertEqual(
            (answer.status, answer.citations, answer.gaps),
            ("partial", (), ("source doc changed during the run",)),
        )

    def test_a_provider_that_fails_the_one_read_leaves_a_recorded_failure(self) -> None:
        class Failing(FakeStructured):
            async def __call__(self, schema, messages, validation_context=None):
                self.calls.append({"kind": "leaf"})
                raise ModelRateLimited("rate limited")

        result = self.read({"doc": numbered(100, {5: f"filler {NEEDLE}"})}, Failing())
        answer = result.questions[0]
        self.assertNotEqual(answer.status, "answered")
        self.assertEqual([item["stage"] for item in result.metrics.abandoned], ["close-read"])  # fmt: skip


class ShortLines(unittest.TestCase):
    """The id prefix of every line counts: a file of short lines is not one read."""

    def test_no_view_is_larger_than_the_window_allows(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "doc"
            # A needle every 2000 lines: every part is worth a close read.
            path.write_text(("x\n" * 1999 + f"{NEEDLE}\n") * 9)
            size = path.stat().st_size
            request = ReadRequest(
                documents=(DocumentRef(name="doc", path=path, size_bytes=size),),
                questions=(Question(question_id="q1", text=QUESTION, kind="explain"),),
            )
            settings = Settings(
                base_url="http://provider.invalid",
                model="test-model",
                api_key="test-key",
                context_window=32_000,
            )
            # The raw bytes alone would fit one read.
            self.assertLess(size, chunk_bytes_for(settings))
            fake = FakeStructured(
                answers={QUESTION: f"the value is {NEEDLE}"},
                needles={QUESTION: NEEDLE},
                wide_findings=True,
            )
            result = asyncio.run(run_read(request, settings, call_structured=fake))
        self.assertEqual(result.questions[0].status, "answered")
        self.assertGreater(result.metrics.skim_calls, 1)
        self.assertGreater(result.metrics.close_read_calls, 1)
        # A view is its lines and their ids; what the window leaves for it.
        limit = chunk_bytes_for(settings) * 1.1
        for call in fake.calls:
            if call["kind"] != "merge":
                self.assertLess(call["bytes"], limit, call)


if __name__ == "__main__":
    unittest.main()
