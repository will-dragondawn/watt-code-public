"""Pipeline tests with a deterministic fake model (no network, no paid calls)."""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import environment  # noqa: E402

environment.enter()

import moved  # noqa: E402
from fake_model import FakeStructured  # noqa: E402
from semantic_service.reading.chunking import (  # noqa: E402
    effective_chunk_bytes,
    split_document,
)
from semantic_service.reading.concurrency import (  # noqa: E402
    AdaptiveConcurrency,
    ModelRateLimited,
    RetryPolicy,
)
from semantic_service.reading.config import Settings  # noqa: E402
from semantic_service.reading.documents import Document  # noqa: E402
from semantic_service.reading.pipeline import run_read  # noqa: E402
from semantic_service.reading.request import (  # noqa: E402
    DocumentRef,
    Question,
    ReadRequest,
)

SMALL_WINDOW = 40_000


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "base_url": "http://provider.invalid",
        "model": "test-model",
        "context_window": SMALL_WINDOW,
        "max_concurrency": 3,
        "api_key": "test-key",
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def _request(
    tmp_path: Path,
    documents: dict[str, str],
    questions: list[str],
) -> object:
    refs = []
    for name, text in documents.items():
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        refs.append(DocumentRef(name=name, path=path, size_bytes=path.stat().st_size))
    return ReadRequest(
        documents=tuple(refs),
        questions=tuple(
            Question(question_id=f"q{index + 1}", text=text, kind="explain")
            for index, text in enumerate(questions)
        ),
    )


def _numbered_document(
    *, lines: int, needle_line: int, needle: str, prefix: str = "filler"
) -> str:
    rows = [f"{prefix} line {index:04d}" for index in range(lines)]
    rows[needle_line] = f"{prefix} {needle}"
    return "\n".join(rows) + "\n"


def _run(request: object, settings: Settings, fake: FakeStructured, **kwargs: object):
    slept: list[float] = []

    async def fake_sleep(delay: float) -> None:
        slept.append(delay)

    limiter = kwargs.pop("limiter", None) or AdaptiveConcurrency(
        settings.max_concurrency
    )
    result = asyncio.run(
        run_read(
            request,  # type: ignore[arg-type]
            settings,
            call_structured=fake,
            limiter=limiter,
            retry_policy=kwargs.pop("retry_policy", RetryPolicy(max_attempts=3)),
            sleep=fake_sleep,
            **kwargs,
        )
    )
    return result, limiter, slept


def test_chunking_is_line_aligned_and_utf8_safe() -> None:
    text = "".join(f"line {index} 🚀\n" for index in range(4_000))
    document = Document.from_bytes("doc", text.encode())
    chunks = split_document(document, chunk_bytes=8_000)
    assert len(chunks) > 1
    assert chunks[0].start == 0 and chunks[-1].end == document.size
    for previous, current in zip(chunks, chunks[1:]):
        assert previous.end == current.start
    line_starts = set(document.line_starts)
    for chunk in chunks:
        assert chunk.start in line_starts
        assert chunk.end == document.size or chunk.end in line_starts
        document.slice_text(chunk)  # decodes, so no split code point


def test_window_sized_chunks_collapse_the_old_32k_slicing() -> None:
    text = "".join(f"line {index:04d}\n" for index in range(80_000))
    document = Document.from_bytes("doc", text.encode())
    wide = split_document(
        document,
        chunk_bytes=effective_chunk_bytes(
            document, _settings(context_window=2_000_000)
        ),
    )
    narrow = split_document(
        document, chunk_bytes=effective_chunk_bytes(document, _settings())
    )
    assert len(wide) == 1
    assert len(narrow) > 5


def test_read_answers_with_exact_byte_citations(tmp_path: Path) -> None:
    needle = "needle-value-42"
    question = "What is the needle value?"
    text = _numbered_document(lines=900, needle_line=750, needle=needle)
    request = _request(tmp_path, {"doc": text}, [question])
    fake = FakeStructured(
        answers={question: "the value is needle-value-42"}, needles={question: needle}
    )
    result, _, _ = _run(request, _settings(), fake)

    answer = result.questions[0]
    assert answer.status == "answered", answer
    assert "needle-value-42" in answer.answer
    assert len(answer.citations) == 1
    citation = answer.citations[0]
    assert citation.document == "doc"
    document = Document.from_bytes("doc", text.encode())
    assert document.line_number(document.text.index(needle)) == 751
    assert citation.line_start == 751 and citation.line_end == 751
    assert (
        text.encode()[citation.start_byte : citation.end_byte].decode()
        == f"filler {needle}\n"
    )
    assert result.stop_reason == "complete"
    assert result.metrics.chunks == 1


def test_unassigned_findings_are_candidates_for_every_question(tmp_path: Path) -> None:
    first, second = "alpha-7", "beta-9"
    questions = ["What is alpha?", "What is beta?"]
    rows = [f"line {index}" for index in range(300)]
    rows[100] = f"value {first}"
    rows[200] = f"value {second}"
    request = _request(tmp_path, {"doc": "\n".join(rows) + "\n"}, questions)
    fake = FakeStructured(
        answers={questions[0]: "alpha-7", questions[1]: "beta-9"},
        needles={questions[0]: first, questions[1]: second},
    )
    # Pretend the map could not assign findings to a question yet.
    original = fake._gist

    def unassigned(human: str, context: dict | None):
        gist = original(human, context)
        return gist.model_copy(
            update={
                "findings": tuple(
                    finding.model_copy(update={"question_index": None})
                    for finding in gist.findings
                )
            }
        )

    fake._gist = unassigned  # type: ignore[method-assign]
    result, _, _ = _run(request, _settings(), fake)
    assert [answer.status for answer in result.questions] == ["answered", "answered"]
    assert "alpha-7" in result.questions[0].answer
    assert "beta-9" in result.questions[1].answer


def test_multiple_batches_merge_bottom_up_and_keep_citations(tmp_path: Path) -> None:
    first, second = "needle-A-11", "needle-B-22"
    question = "What are both values?"
    rows = [f"filler line {index:04d}" for index in range(4_000)]
    rows[10] = f"first {first}"
    rows[3_500] = f"second {second}"
    text = "\n".join(rows) + "\n"
    request = _request(tmp_path, {"doc": text}, [question])
    fake = FakeStructured(
        answers={question: f"{first} and {second}"},
        needles={question: (first, second)},
        wide_findings=True,
    )
    result, _, _ = _run(
        request,
        _settings(context_window=SMALL_WINDOW, max_concurrency=2),
        fake,
        retry_policy=RetryPolicy(max_attempts=2),
    )
    assert result.metrics.close_read_calls >= 2, result.metrics
    assert result.metrics.merge_calls >= 1, result.metrics
    answer = result.questions[0]
    assert answer.status == "answered", answer
    covered = "".join(
        text.encode()[citation.start_byte : citation.end_byte].decode()
        for citation in answer.citations
    )
    assert first in covered and second in covered
    assert all(
        citation.line_start <= citation.line_end for citation in answer.citations
    )


def test_rate_limit_backs_off_and_retries_without_failing_the_run(
    tmp_path: Path,
) -> None:
    question = "Where is the bad chunk value?"
    needle = "needle-ok"
    rows = [f"chunk line {index:04d}" for index in range(6_000)]
    rows[20] = f"value {needle}"
    rows[5_000] = "BADCHUNK marker"
    request = _request(tmp_path, {"doc": "\n".join(rows) + "\n"}, [question])

    def fail_twice(human: str, attempt: int) -> Exception | None:
        if "BADCHUNK" in human and attempt <= 2:
            return ModelRateLimited("429", retry_after=0.25)
        return None

    fake = FakeStructured(
        answers={question: needle}, needles={question: needle}, fail_skim=fail_twice
    )
    result, limiter, slept = _run(
        request, _settings(context_window=SMALL_WINDOW, max_concurrency=4), fake
    )
    assert result.stop_reason == "complete"
    assert result.metrics.abandoned == []
    assert slept.count(0.25) == 2
    assert result.metrics.skim_calls > 1
    assert result.questions[0].status == "answered"
    assert limiter.max_observed >= 1


def test_persistent_429_abandons_only_that_chunk_and_records_it(tmp_path: Path) -> None:
    question = "Where is the good value?"
    needle = "needle-ok"
    rows = [f"chunk line {index:04d}" for index in range(6_000)]
    rows[5] = f"value {needle}"
    rows[5_000] = "BADCHUNK marker"
    request = _request(tmp_path, {"doc": "\n".join(rows) + "\n"}, [question])

    def always(human: str, attempt: int) -> Exception | None:
        if "BADCHUNK" in human and "Text part" in human:
            return ModelRateLimited("429", retry_after=0)
        return None

    fake = FakeStructured(
        answers={question: needle}, needles={question: needle}, fail_skim=always
    )
    result, _, _ = _run(
        request,
        _settings(context_window=SMALL_WINDOW, max_concurrency=2),
        fake,
        retry_policy=RetryPolicy(max_attempts=3),
    )
    assert result.stop_reason == "rate_limited"
    assert len(result.metrics.abandoned) == 1
    abandoned = result.metrics.abandoned[0]
    assert abandoned["stage"] == "skim"
    assert "rate limited" in abandoned["reason"]
    assert abandoned["attempts"] == 3
    # The run still answered from the readable chunks, with an explicit gap.
    answer = result.questions[0]
    assert needle in answer.answer
    assert answer.status == "partial"
    assert any("could not be read" in gap for gap in answer.gaps)


def test_concurrency_reaches_the_cap_without_rate_limits(tmp_path: Path) -> None:
    question = "What is the value?"
    documents = {}
    for index in range(12):
        documents[f"doc{index}"] = _numbered_document(
            lines=1000, needle_line=5, needle=f"needle-{index}", prefix=f"filler{index}"
        )  # more than one close read holds, so that every document is skimmed
    request = _request(tmp_path, documents, [question])
    fake = FakeStructured(
        answers={question: "needle-0"},
        needles={question: "needle-0"},
        delay=0.02,
    )
    settings = _settings(context_window=SMALL_WINDOW, max_concurrency=4)
    limiter = AdaptiveConcurrency(settings.max_concurrency)
    _, limiter, _ = _run(request, settings, fake, limiter=limiter)
    assert limiter.max_observed == 4
    assert limiter.limit == 4


def test_unknown_evidence_key_is_rejected_and_reported(tmp_path: Path) -> None:
    question = "What is the value?"
    request = _request(
        tmp_path,
        {"doc": _numbered_document(lines=100, needle_line=20, needle="x")},
        [question],
    )
    fake = FakeStructured(
        answers={question: "x"}, needles={question: "x"}, bad_citation=True
    )
    result, _, _ = _run(request, _settings(), fake)
    answer = result.questions[0]
    assert answer.status == "unanswered"
    assert not answer.citations
    assert any(
        "invalid citations" in gap or "not in this view" in gap for gap in answer.gaps
    )


def test_invalid_citation_gets_one_repair_and_then_answers(tmp_path: Path) -> None:
    question = "What is the needle value?"
    needle = "needle-repair"
    request = _request(
        tmp_path,
        {"doc": _numbered_document(lines=200, needle_line=120, needle=needle)},
        [question],
    )
    fake = FakeStructured(
        answers={question: needle}, needles={question: needle}, bad_citation=1
    )
    result, _, _ = _run(request, _settings(), fake)
    answer = result.questions[0]
    assert answer.status == "answered", answer
    assert needle in answer.answer
    assert answer.citations
    # Original attempt plus the one citation repair.
    assert result.metrics.attempts >= 2


def test_answer_fact_ids_accept_a_harmless_naming_variant() -> None:
    from semantic_service.reading.documents import Document, Span
    from semantic_service.reading.schemas import (
        FactDraft,
        ReadingDraft,
        validate_leaf_draft,
    )
    from semantic_service.reading.views import build_view

    document = Document.from_bytes("doc", b"needle 11\n")
    view = build_view({"doc": document}, [Span("doc", 0, document.size)])
    draft = ReadingDraft(
        facts=(
            FactDraft(id="f1", text="needle 11", support_ids=("1",)),
            FactDraft(id="f2", text="other", support_ids=("1",)),
        ),
        answer="11",
        answer_fact_ids=("1",),
        status="answered",
    )
    validation = validate_leaf_draft(node_id="n", draft=draft, view=view)
    assert validation.invalid_notes == ()
    assert validation.answer_fact_keys == ("n:f1",)


def test_unanswered_answer_text_is_cleared(tmp_path: Path) -> None:
    question = "Who approved it?"
    request = _request(
        tmp_path,
        {"doc": _numbered_document(lines=50, needle_line=5, needle="x")},
        [question],
    )
    fake = FakeStructured(answers={question: "x"}, needles={question: "x"})

    original = fake._draft

    def unanswered(human: str, kind: str):
        draft = original(human, kind)
        if kind == "leaf":
            return draft.model_copy(
                update={"status": "unanswered", "answer": "Unanswered: not in the memo"}
            )
        return draft

    fake._draft = unanswered  # type: ignore[method-assign]
    result, _, _ = _run(request, _settings(), fake)
    answer = result.questions[0]
    assert answer.status == "unanswered"
    assert answer.answer == ""
    assert answer.citations == ()


def test_experiment_source_does_not_import_the_old_reading_agent() -> None:
    root = environment.PACKAGE / "semantic_service" / "reading"
    forbidden = re.compile(
        r"^\s*(from|import)\s+(reading_agent|watt_reading_agent)\b", re.MULTILINE
    )
    offenders = [
        path.name
        for path in root.glob("*.py")
        if forbidden.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_settings_can_switch_models_with_coherent_windows() -> None:
    for window in (SMALL_WINDOW, 2_000_000):
        settings = _settings(context_window=window)
        assert settings.context_window == window


def test_assigned_and_unassigned_findings_are_both_candidates() -> None:
    from types import SimpleNamespace

    from semantic_service.reading.documents import Span
    from semantic_service.reading.pipeline import _select_candidates, _SkimResult
    from semantic_service.reading.schemas import GistFinding, GistOutput
    from semantic_service.reading.views import build_view

    text = "direct fact about the default\nidentity link for the exception\ntail\n"
    document = Document.from_bytes("doc", text.encode())
    spans = [Span("doc", 0, document.size)]
    view = build_view({"doc": document}, spans)
    gist = GistOutput(
        gist="two findings",
        findings=(
            GistFinding(ids=[1, 1], question_index=1, note="direct"),
            GistFinding(ids=[2, 2], question_index=None, note="dependency"),
        ),
    )
    skims = [_SkimResult(span=spans[0], view=view, gist=gist, outcome=None)]
    questions = [SimpleNamespace(question_id="q1")]

    candidates, dropped, dropped_by_question = _select_candidates(
        skims, questions, {"doc": document}, {"doc": spans}
    )

    assert dropped == 0
    assert dropped_by_question == {"q1": 0}
    rendered = "\n".join(
        text.encode()[span.start : span.end].decode() for span in candidates["q1"]
    )
    assert "direct fact" in rendered
    assert "identity link" in rendered


def test_ambiguous_document_line_number_is_not_used_as_evidence() -> None:
    from semantic_service.reading.documents import Span
    from semantic_service.reading.schemas import (
        FactDraft,
        ReadingDraft,
        validate_leaf_draft,
    )
    from semantic_service.reading.views import build_view

    def document(name: str) -> Document:
        rows = [f"{name} line {index}" for index in range(600)]
        return Document.from_bytes(name, ("\n".join(rows) + "\n").encode())

    first, second = document("a"), document("b")
    ranges = [
        Span(
            name,
            doc.line_starts[450],
            doc.line_starts[551],
        )
        for name, doc in (("a", first), ("b", second))
    ]
    view = build_view({"a": first, "b": second}, ranges)
    # 500 is not a view-local id here (the view has ~202 segments), and both
    # documents render a line 500: accepting the first would cite the wrong file.
    assert view.segment(500) is None
    assert len(view.line_matches(500)) == 2
    assert view.resolve(500) is None

    draft = ReadingDraft(
        facts=(FactDraft(id="f1", text="a claim", support_ids=("500",)),),
        answer="a claim",
        answer_fact_ids=("f1",),
        status="answered",
    )
    validation = validate_leaf_draft(node_id="leaf", draft=draft, view=view)
    assert validation.facts == ()
    assert any("ambiguous" in note for note in validation.invalid_notes)


def test_dropped_finding_marks_the_affected_question_partial(tmp_path: Path) -> None:
    needle = "needle-value-42"
    question = "What is the needle value?"
    # Several chunks: a single one is close-read without a skim, and has no findings.
    text = _numbered_document(lines=9000, needle_line=7500, needle=needle)
    request = _request(tmp_path, {"doc": text}, [question])
    fake = FakeStructured(
        answers={question: "the value is needle-value-42"},
        needles={question: needle},
        dropped_findings=1,
    )
    result, _, _ = _run(request, _settings(), fake)
    answer = result.questions[0]
    assert answer.status == "partial"
    assert any("could not be located" in gap for gap in answer.gaps)
    # The fake drops one finding in every skim.
    assert result.metrics.chunks > 1
    assert result.metrics.dropped_findings == result.metrics.chunks


MovedTests = moved.suite(globals())
