"""The reading-v2 pipeline: chunks → skim map → close read → synthesis → audit.

Orchestration is plain asyncio, not a graph framework: the experiment has one
linear flow with three concurrent fan-outs (skim chunks, close-read batches,
merge groups). Accuracy machinery is kept: the model only cites view-local line
ids, the program maps them to exact bytes, facts without valid evidence are
dropped and recorded, and multiple reading results are merged bottom-up rather
than dropped or truncated.

A provider 429 never fails the run: the adaptive limiter slows down, the call
backs off and retries, and only an exhausted retry budget abandons that one
chunk/batch, which is recorded in the result.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from .chunking import effective_chunk_bytes, split_span, view_share
from .concurrency import (
    AdaptiveConcurrency,
    CallOutcome,
    RetryPolicy,
    call_with_retry,
)
from .config import Settings
from .documents import Document, Span, merge_spans
from .request import ReadRequest
from .schemas import (
    LEAF_SYSTEM,
    MERGE_SYSTEM,
    SKIM_SYSTEM,
    GistOutput,
    MergeAttempt,
    ReadingDraft,
    SynthesisNode,
    answer_spans,
    build_fact_index,
    build_merge_prompt,
    make_incomplete_root,
    make_leaf_node,
    make_merge_node,
    pack_for_merge,
    reduce_question,
    render_child,
    validate_leaf_draft,
    validate_merge_draft,
)
from .types import SchemaError, Usage
from .views import View, build_view, render_question_header

# How much header/context to add around a located excerpt: enough to carry the
# heading or condition that gives the range meaning, without re-reading the file.
CANDIDATE_CONTEXT_LINES = 2
# Citation-invalid replies get two repair attempts; each is a full logical call,
# so worst-case spend is (1 + 2) x max_attempts of one prompt.
MAX_REPAIRS = 2
REPAIR_PROMPT = (
    "Return again as valid structured output for the same input. "
    "Fix these problems (schema or citation ids): "
)

StructuredCall = Callable[
    [type[BaseModel], list[dict[str, str]], dict[str, Any] | None],
    Awaitable[tuple[BaseModel, Usage]],
]
Validator = Callable[[BaseModel], None]


@dataclass(frozen=True)
class Citation:
    document: str
    line_start: int
    line_end: int
    start_byte: int
    end_byte: int


@dataclass(frozen=True)
class QuestionResult:
    question_id: str
    status: str
    answer: str
    citations: tuple[Citation, ...]
    gaps: tuple[str, ...]


@dataclass
class RunMetrics:
    model: str
    context_window: int
    documents: int
    total_bytes: int
    chunks: int
    reported_model: str = ""
    skim_calls: int = 0
    close_read_calls: int = 0
    merge_calls: int = 0
    attempts: int = 0
    max_concurrency: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    reasoning_tokens_reported: bool = False
    cache_read_tokens: int = 0
    unknown_usage_attempts: int = 0
    dropped_findings: int = 0
    stage_ms: dict[str, float] = field(default_factory=dict)
    wall_ms: float = 0.0
    abandoned: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class ReadResult:
    questions: tuple[QuestionResult, ...]
    metrics: RunMetrics
    stop_reason: str

    def to_json(self) -> dict[str, Any]:
        return {
            "stop_reason": self.stop_reason,
            "questions": [
                {
                    "question_id": question.question_id,
                    "status": question.status,
                    "answer": question.answer,
                    "gaps": list(question.gaps),
                    "citations": [
                        {
                            "document": citation.document,
                            "line_start": citation.line_start,
                            "line_end": citation.line_end,
                            "start_byte": citation.start_byte,
                            "end_byte": citation.end_byte,
                        }
                        for citation in question.citations
                    ],
                }
                for question in self.questions
            ],
            "metrics": {
                "model": self.metrics.model,
                "reported_model": self.metrics.reported_model,
                "context_window": self.metrics.context_window,
                "documents": self.metrics.documents,
                "total_bytes": self.metrics.total_bytes,
                "chunks": self.metrics.chunks,
                "skim_calls": self.metrics.skim_calls,
                "close_read_calls": self.metrics.close_read_calls,
                "merge_calls": self.metrics.merge_calls,
                "attempts": self.metrics.attempts,
                "max_concurrency": self.metrics.max_concurrency,
                "input_tokens": self.metrics.input_tokens,
                "output_tokens": self.metrics.output_tokens,
                "reasoning_tokens": self.metrics.reasoning_tokens,
                "reasoning_tokens_reported": self.metrics.reasoning_tokens_reported,
                "cache_read_tokens": self.metrics.cache_read_tokens,
                "unknown_usage_attempts": self.metrics.unknown_usage_attempts,
                "dropped_findings": self.metrics.dropped_findings,
                "stage_ms": self.metrics.stage_ms,
                "wall_ms": self.metrics.wall_ms,
                "abandoned": self.metrics.abandoned,
            },
        }


@dataclass
class _SkimResult:
    span: Span
    view: View | None
    gist: GistOutput | None
    outcome: CallOutcome[Any] | None
    reason: str = ""


@dataclass
class _Leaf:
    node: SynthesisNode | None
    reason: str = ""
    nodes: tuple[SynthesisNode, ...] = ()


def _select_candidates(
    skims: Sequence["_SkimResult"],
    questions: Sequence[Any],
    documents: dict[str, Document],
    selected: dict[str, Sequence[Span]],
) -> tuple[dict[str, list[Span]], int, dict[str, int]]:
    """Map skim findings to close-read candidates, keeping unassigned ones.

    An unassigned finding is a possible cross-material dependency, not noise: the
    chunk that cannot see a name's meaning in another file is exactly where the
    exception or identity link lives. It joins every question's candidates, while
    an assigned finding joins only its question. Dropping unassigned findings as
    soon as any assigned finding exists would silently lose those premises.

    Returns the candidates per question, the total number of unmapped findings,
    and how many of them affect each question. An unmapped finding without a
    usable ``question_index`` could have belonged to any question, so it is
    attributed conservatively to all of them.
    """
    assigned: dict[str, list[Span]] = {
        question.question_id: [] for question in questions
    }
    fallback: dict[str, list[Span]] = {
        question.question_id: [] for question in questions
    }
    question_ids = [question.question_id for question in questions]
    dropped_by_question = {question_id: 0 for question_id in question_ids}
    dropped = 0

    def record_drop(question_index: int | None) -> None:
        nonlocal dropped
        dropped += 1
        if question_index is not None and 1 <= question_index <= len(questions):
            affected = (question_ids[question_index - 1],)
        else:
            affected = tuple(question_ids)
        for question_id in affected:
            dropped_by_question[question_id] += 1

    for skim in skims:
        if skim.gist is None or skim.view is None:
            continue
        for finding in skim.gist.findings:
            start_line = skim.view.segment(finding.ids[0])
            end_line = skim.view.segment(finding.ids[1])
            if (
                start_line is None
                or end_line is None
                or start_line.document != end_line.document
            ):
                record_drop(finding.question_index)
                continue
            document = documents[start_line.document]
            found = Span(document.name, start_line.start, end_line.end)
            span = document.expand(found, lines=CANDIDATE_CONTEXT_LINES)
            # The context lines stay inside the section the finding is in:
            # nothing outside the selected sections goes to the model.
            section = next(
                part
                for part in selected[document.name]
                if part.start <= found.start < part.end
            )
            span = Span(
                document.name,
                max(span.start, section.start),
                min(span.end, section.end),
            )
            if finding.question_index is None:
                for question in questions:
                    fallback[question.question_id].append(span)
                continue
            target = finding.question_index - 1
            if 0 <= target < len(questions):
                assigned[questions[target].question_id].append(span)
            else:
                record_drop(finding.question_index)
    candidates = {
        question.question_id: list(
            dict.fromkeys(
                [*assigned[question.question_id], *fallback[question.question_id]]
            )
        )
        for question in questions
    }
    return candidates, dropped, dropped_by_question


async def run_read(
    request: ReadRequest,
    settings: Settings,
    *,
    call_structured: StructuredCall,
    sections: Mapping[str, Sequence[Span]] | None = None,
    contents: Mapping[str, bytes] | None = None,
    limiter: AdaptiveConcurrency | None = None,
    retry_policy: RetryPolicy | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    clock: Callable[[], float] = time.perf_counter,
) -> ReadResult:
    """Run one read over the request's documents and questions.

    ``sections`` gives, per document name, the byte spans to read (merged, on
    line boundaries); a document it does not name is read whole. ``contents``
    gives, per document name, the bytes the caller already read: the spans were
    computed on them, so they are what is read, not the file a second time.
    """
    started = clock()
    run_id = f"reading-v2-{hashlib.sha256(str(started).encode()).hexdigest()[:10]}"
    documents: dict[str, Document] = {}
    for ref in request.documents:
        data = (contents or {}).get(ref.name)
        if data is None:
            data = ref.path.read_bytes()
        if len(data) != ref.size_bytes:
            raise ValueError(f"document {ref.name!r} changed after the entry check")
        documents[ref.name] = Document.from_bytes(ref.name, data)

    adaptive = limiter or AdaptiveConcurrency(settings.max_concurrency)
    policy = retry_policy or RetryPolicy()

    metrics = RunMetrics(
        model=settings.model,
        context_window=settings.context_window,
        documents=len(documents),
        total_bytes=sum(document.size for document in documents.values()),
        chunks=0,
    )

    selected: dict[str, Sequence[Span]] = {
        name: (sections or {}).get(name) or [Span(name, 0, document.size)]
        for name, document in documents.items()
    }
    chunks: list[Span] = []
    for document in documents.values():
        chunk_bytes = effective_chunk_bytes(document, settings)
        for section in selected[document.name]:
            chunks.extend(split_span(document, section, chunk_bytes))
    metrics.chunks = len(chunks)

    stage_ms: dict[str, float] = {}
    stage_start = clock()
    # When one close read can hold everything, a skim would only repeat it
    # (baseline trial 1: same answers, 59% less time).
    skip_skim = (
        sum(view_share(documents[chunk.document], chunk, settings) for chunk in chunks)
        <= 1
    )
    skims = await asyncio.gather(
        *(
            _skim_chunk(
                span=span,
                documents=documents,
                request=request,
                call_structured=call_structured,
                limiter=adaptive,
                policy=policy,
                sleep=sleep,
                metrics=metrics,
            )
            for index, span in enumerate(() if skip_skim else chunks)
        )
    )
    stage_ms["skim"] = (clock() - stage_start) * 1000

    unread_note = _unread_note(skims)
    candidates, dropped_findings, dropped_by_question = _select_candidates(
        skims, request.questions, documents, selected
    )
    metrics.dropped_findings = dropped_findings
    if skip_skim:
        candidates = {
            question.question_id: list(chunks) for question in request.questions
        }

    stage_start = clock()
    leaf_tasks: list[tuple[str, int, Awaitable[_Leaf]]] = []
    batches: dict[str, list[list[Span]]] = {}
    for question in request.questions:
        merged = merge_spans(candidates[question.question_id])
        batches[question.question_id] = _partition(merged, settings, documents)
        for batch_index, group in enumerate(batches[question.question_id]):
            leaf_tasks.append(
                (
                    question.question_id,
                    batch_index,
                    _close_read(
                        run_id=run_id,
                        question_id=question.question_id,
                        question=question.text,
                        kind=question.kind,
                        batch_index=batch_index,
                        batch_count=len(batches[question.question_id]),
                        ranges=group,
                        documents=documents,
                        task_context=request.task_context,
                        unread=unread_note,
                        call_structured=call_structured,
                        limiter=adaptive,
                        policy=policy,
                        sleep=sleep,
                        metrics=metrics,
                    ),
                )
            )
    leaf_results = await asyncio.gather(*(task for _, _, task in leaf_tasks))
    stage_ms["close_read"] = (clock() - stage_start) * 1000

    leaves: dict[str, list[SynthesisNode]] = {
        question.question_id: [] for question in request.questions
    }
    leaf_failures: dict[str, list[str]] = {
        question.question_id: [] for question in request.questions
    }
    for (question_id, _, _), leaf in zip(leaf_tasks, leaf_results):
        if leaf.node is not None:
            leaves[question_id].append(leaf.node)
        else:
            leaf_failures[question_id].append(leaf.reason or "close-read failed")

    stage_start = clock()
    synth_results = await asyncio.gather(
        *(
            _synthesize_question(
                run_id=run_id,
                question_id=question.question_id,
                question=question.text,
                kind=question.kind,
                task_context=request.task_context,
                leaves=leaves[question.question_id],
                call_structured=call_structured,
                limiter=adaptive,
                policy=policy,
                sleep=sleep,
                metrics=metrics,
                context_window=settings.context_window,
            )
            for question in request.questions
        )
    )
    stage_ms["synthesis"] = (clock() - stage_start) * 1000
    roots = dict(
        zip((question.question_id for question in request.questions), synth_results)
    )

    stage_start = clock()
    answers = _finalize(
        request=request,
        documents=documents,
        roots=roots,
        leaves=leaves,
        leaf_failures=leaf_failures,
        skims=skims,
        dropped_by_question=dropped_by_question,
    )
    stage_ms["audit"] = (clock() - stage_start) * 1000

    metrics.reported_model = getattr(call_structured, "provider_model", None) or ""
    usage_log = getattr(call_structured, "attempt_usage", None)
    if isinstance(usage_log, list):
        # Every response is billed whether or not it parsed, so these totals come
        # from the physical attempts, not only from the accepted answers.
        metrics.attempts = len(usage_log)
        metrics.unknown_usage_attempts = sum(1 for usage in usage_log if usage is None)
        metrics.input_tokens = sum(
            usage.input_tokens for usage in usage_log if usage is not None
        )
        metrics.output_tokens = sum(
            usage.output_tokens for usage in usage_log if usage is not None
        )
        known_usage = [usage for usage in usage_log if usage is not None]
        metrics.reasoning_tokens = sum(usage.reasoning_tokens for usage in known_usage)
        # True only when every billed response actually reported the field. A
        # reported zero and a missing field must not look identical to callers.
        metrics.reasoning_tokens_reported = bool(known_usage) and all(
            usage.reasoning_reported for usage in known_usage
        )
        metrics.cache_read_tokens = sum(
            usage.cache_read_tokens for usage in known_usage
        )

    metrics.stage_ms = stage_ms
    metrics.wall_ms = (clock() - started) * 1000
    metrics.max_concurrency = adaptive.max_observed
    stop_reason = "complete"
    if metrics.abandoned:
        stop_reason = "rate_limited"
    elif any(question.status != "answered" for question in answers):
        stop_reason = "insufficient_material"
    if metrics.abandoned:
        stop_reason = (
            "citation_invalid"
            if all(item.get("kind") == "schema" for item in metrics.abandoned)
            else "rate_limited"
        )
    return ReadResult(
        questions=tuple(answers), metrics=metrics, stop_reason=stop_reason
    )


async def _ask(
    *,
    call_structured: StructuredCall,
    schema: type[BaseModel],
    messages: list[dict[str, str]],
    validation_context: dict[str, Any] | None,
    limiter: AdaptiveConcurrency,
    policy: RetryPolicy,
    sleep: Callable[[float], Awaitable[None]],
    validator: Validator | None = None,
) -> CallOutcome[tuple[BaseModel, Usage]]:
    """One logical structured call with bounded retries and up to two repairs.

    ``validator`` runs after Pydantic parsing (for example, citation ids checked
    against the view). A failure is treated like a schema error and gets the same
    repair message. Each repair is a full call, so the worst-case attempt budget
    is ``(1 + MAX_REPAIRS) * max_attempts``.
    """
    total_attempts = 0
    repair_messages = messages
    for repair_round in range(MAX_REPAIRS + 1):
        outcome = await call_with_retry(
            lambda: call_structured(schema, repair_messages, validation_context),
            limiter=limiter,
            policy=policy,
            sleep=sleep,
        )
        total_attempts += outcome.attempts
        if outcome.value is not None and validator is not None:
            try:
                validator(outcome.value[0])
            except SchemaError as exc:
                outcome = CallOutcome(None, total_attempts, True, str(exc))
        if outcome.value is not None:
            return CallOutcome(outcome.value, total_attempts)
        if not outcome.reason.startswith("schema:") or repair_round >= MAX_REPAIRS:
            return CallOutcome(None, total_attempts, True, outcome.reason)
        feedback = outcome.reason[len("schema:") :]
        repair_messages = [
            *messages,
            {"role": "user", "content": REPAIR_PROMPT + feedback},
        ]
    return CallOutcome(None, total_attempts, True, "schema repair exhausted")


def _record_usage(
    metrics: RunMetrics, outcome: CallOutcome[tuple[BaseModel, Usage]]
) -> None:
    metrics.attempts += outcome.attempts
    if outcome.value is not None:
        usage = outcome.value[1]
        metrics.input_tokens += usage.input_tokens
        metrics.output_tokens += usage.output_tokens
        metrics.reasoning_tokens += usage.reasoning_tokens


def _abandon(
    metrics: RunMetrics,
    *,
    stage: str,
    span: Span | None,
    reason: str,
    attempts: int,
    kind: str = "call",
) -> None:
    entry: dict[str, Any] = {
        "stage": stage,
        "reason": reason,
        "attempts": attempts,
        "kind": kind,
    }
    if span is not None:
        entry.update({"document": span.document, "start": span.start, "end": span.end})
    metrics.abandoned.append(entry)


async def _skim_chunk(
    *,
    span: Span,
    documents: dict[str, Document],
    request: ReadRequest,
    call_structured: StructuredCall,
    limiter: AdaptiveConcurrency,
    policy: RetryPolicy,
    sleep: Callable[[float], Awaitable[None]],
    metrics: RunMetrics,
) -> _SkimResult:
    view = build_view(documents, [span])
    questions = "\n".join(
        f"{position + 1}. {question.text}"
        for position, question in enumerate(request.questions)
    )
    context = request.task_context.strip()
    header = f"Context:\n{context}\n\n" if context else ""
    # The text comes first: a later question on the same text then hits the
    # provider's prompt cache (baseline trial 2).
    human = f"Text part:\n{view.render()}\n\n{header}Questions:\n{questions}"
    messages: list[dict[str, str]] = [
        {"role": "system", "content": SKIM_SYSTEM},
        {"role": "user", "content": human},
    ]
    outcome = await _ask(
        call_structured=call_structured,
        schema=GistOutput,
        messages=messages,
        validation_context={
            "line_count": len(view.lines),
            "question_count": len(request.questions),
        },
        limiter=limiter,
        policy=policy,
        sleep=sleep,
    )
    metrics.skim_calls += 1
    _record_usage(metrics, outcome)
    if outcome.value is None:
        reason = outcome.reason or "skim failed"
        _abandon(
            metrics, stage="skim", span=span, reason=reason, attempts=outcome.attempts
        )
        return _SkimResult(
            span=span, view=view, gist=None, outcome=outcome, reason=reason
        )
    gist = outcome.value[0]
    assert isinstance(gist, GistOutput)
    return _SkimResult(span=span, view=view, gist=gist, outcome=outcome)


async def _close_read(
    *,
    run_id: str,
    question_id: str,
    question: str,
    kind: str,
    batch_index: int,
    batch_count: int,
    ranges: Sequence[Span],
    documents: dict[str, Document],
    task_context: str,
    unread: str,
    call_structured: StructuredCall,
    limiter: AdaptiveConcurrency,
    policy: RetryPolicy,
    sleep: Callable[[float], Awaitable[None]],
    metrics: RunMetrics,
) -> _Leaf:
    if not ranges:
        return _Leaf(node=None, reason="")
    view = build_view(documents, ranges)
    header = render_question_header(
        question=question,
        kind=kind,
        task_context=task_context,
        incomplete=False,
        unread=unread,
    )
    messages: list[dict[str, str]] = [
        {"role": "system", "content": LEAF_SYSTEM},
        # The text first, for the provider's prompt cache (baseline trial 2).
        {
            "role": "user",
            "content": f"Text:\n{view.render()}\n\n"
            + header.removesuffix("\n\nText:\n"),
        },
    ]
    node_id = f"{run_id}:{question_id}:b{batch_index}"

    def validate(draft: BaseModel) -> None:
        if not isinstance(draft, ReadingDraft):
            return
        checked = validate_leaf_draft(node_id=node_id, draft=draft, view=view)
        if checked.invalid_notes:
            defined = ", ".join(fact.id for fact in draft.facts) or "(none)"
            raise SchemaError(
                "invalid citations: "
                + "; ".join(checked.invalid_notes[:5])
                + f". This input only has line ids 1..{len(view.lines)}; cite only "
                + f"those ids. The fact ids defined in the reply are: {defined}; "
                + "answer_fact_ids must use exactly those ids"
            )

    outcome = await _ask(
        call_structured=call_structured,
        schema=ReadingDraft,
        messages=messages,
        validation_context=None,
        limiter=limiter,
        policy=policy,
        sleep=sleep,
        validator=validate,
    )
    metrics.close_read_calls += 1
    _record_usage(metrics, outcome)
    if outcome.value is None:
        raw_reason = outcome.reason or "close-read failed"
        schema_failure = raw_reason.startswith("schema:")
        reason = "invalid citations after repair" if schema_failure else raw_reason
        _abandon(
            metrics,
            stage="close-read",
            span=ranges[0],
            reason=f"{question_id}: {raw_reason}",
            attempts=outcome.attempts,
            kind="schema" if schema_failure else "call",
        )
        return _Leaf(node=None, reason=reason)
    draft = outcome.value[0]
    assert isinstance(draft, ReadingDraft)
    validation = validate_leaf_draft(node_id=node_id, draft=draft, view=view)
    node = make_leaf_node(
        node_id=node_id, question_id=question_id, validation=validation
    )
    if validation.invalid_notes:
        node = node.model_copy(
            update={"gaps": tuple(validation.gaps) + validation.invalid_notes}
        )
    return _Leaf(node=node)


async def _synthesize_question(
    *,
    run_id: str,
    question_id: str,
    question: str,
    kind: str,
    task_context: str,
    leaves: Sequence[SynthesisNode],
    call_structured: StructuredCall,
    limiter: AdaptiveConcurrency,
    policy: RetryPolicy,
    sleep: Callable[[float], Awaitable[None]],
    metrics: RunMetrics,
    context_window: int,
) -> _Leaf:
    if not leaves:
        return _Leaf(node=None, reason="")
    if len(leaves) == 1:
        return _Leaf(node=leaves[0], nodes=(leaves[0],))
    fixed_bytes = len(
        (
            MERGE_SYSTEM
            + f"Original question [{kind}]:\n{question}\n\nChild reading results:\n"
        ).encode("utf-8")
    )
    counter = {"n": 0}
    merge_nodes: list[SynthesisNode] = []

    def pack(frontier: Sequence[SynthesisNode]) -> list[list[SynthesisNode]]:
        return pack_for_merge(
            frontier=frontier,
            fixed_bytes=fixed_bytes,
            rendered_bytes={
                node.node_id: len(_render_child_bytes(node)) for node in frontier
            },
            context_limit=context_window,
            output_tokens=2_048,
        )

    async def merge_group(group: Sequence[SynthesisNode]) -> MergeAttempt:
        counter["n"] += 1
        node_id = f"{run_id}:{question_id}:m{counter['n']}"
        input_facts = {}
        for child in group:
            for fact in child.facts:
                input_facts[fact.key] = fact
        messages: list[dict[str, str]] = [
            {"role": "system", "content": MERGE_SYSTEM},
            {
                "role": "user",
                "content": build_merge_prompt(
                    question=question,
                    kind=kind,
                    task_context=task_context,
                    children=group,
                ),
            },
        ]

        def validate(draft: BaseModel) -> None:
            if not isinstance(draft, ReadingDraft):
                return
            checked = validate_merge_draft(
                node_id=node_id, draft=draft, input_facts=input_facts
            )
            if checked.invalid_notes:
                valid_keys = ", ".join(sorted(input_facts)[:20])
                defined = ", ".join(fact.id for fact in draft.facts) or "(none)"
                raise SchemaError(
                    "invalid citation keys: "
                    + "; ".join(checked.invalid_notes[:5])
                    + f". This input only supplies these fact keys: {valid_keys}. "
                    + f"The fact ids defined in the reply are: {defined}; "
                    + "answer_fact_ids must use exactly those ids"
                )

        outcome = await _ask(
            call_structured=call_structured,
            schema=ReadingDraft,
            messages=messages,
            validation_context=None,
            limiter=limiter,
            policy=policy,
            sleep=sleep,
            validator=validate,
        )
        metrics.merge_calls += 1
        _record_usage(metrics, outcome)
        if outcome.value is None:
            raw_reason = outcome.reason or "merge failed"
            schema_failure = raw_reason.startswith("schema:")
            reason = "invalid citations after repair" if schema_failure else raw_reason
            _abandon(
                metrics,
                stage="merge",
                span=None,
                reason=f"{question_id}: {raw_reason}",
                attempts=outcome.attempts,
                kind="schema" if schema_failure else "call",
            )
            return MergeAttempt(None, reason)
        draft = outcome.value[0]
        assert isinstance(draft, ReadingDraft)
        validation = validate_merge_draft(
            node_id=node_id, draft=draft, input_facts=input_facts
        )
        node = make_merge_node(
            node_id=node_id,
            question_id=question_id,
            validation=validation,
            child_ids=[child.node_id for child in group],
        )
        if validation.invalid_notes:
            node = node.model_copy(
                update={"gaps": tuple(validation.gaps) + validation.invalid_notes}
            )
        merge_nodes.append(node)
        return MergeAttempt(node)

    outcome = await reduce_question(leaves, pack=pack, merge_group=merge_group)
    if outcome.root is not None:
        return _Leaf(node=outcome.root, nodes=(*leaves, *merge_nodes))
    incomplete = make_incomplete_root(
        node_id=f"{run_id}:{question_id}:incomplete",
        question_id=question_id,
        frontier=outcome.frontier,
        reason=outcome.reason or "merge_failed",
    )
    return _Leaf(
        node=incomplete,
        reason=outcome.reason or "merge_failed",
        nodes=(*leaves, *merge_nodes, incomplete),
    )


def _render_child_bytes(node: SynthesisNode) -> bytes:
    return render_child(node).encode("utf-8")


def _partition(
    spans: Sequence[Span], settings: Settings, documents: dict[str, Document]
) -> list[list[Span]]:
    """Greedily group exact ranges into close-read batches that fit one view.

    Not as in v2, which counted source bytes only: a file of short lines grows
    several times when each line gets its id prefix.
    """
    pieces: list[Span] = []
    for span in spans:
        document = documents[span.document]
        pieces.extend(
            split_span(document, span, effective_chunk_bytes(document, settings))
        )
    groups: list[list[Span]] = []
    current: list[Span] = []
    used = 0.0
    for piece in pieces:
        share = view_share(documents[piece.document], piece, settings)
        if current and used + share > 1:
            groups.append(current)
            current = []
            used = 0.0
        current.append(piece)
        used += share
    if current:
        groups.append(current)
    return groups


def _unread_note(skims: Sequence[_SkimResult]) -> str:
    abandoned = [skim for skim in skims if skim.gist is None]
    if not abandoned:
        return ""
    return (
        f"Note: {len(abandoned)} part(s) of the material could not be read "
        "(provider rate limit or read failure). Answer only from the text shown; "
        "if the answer depends on a missing part, mark the question partial and say "
        "what is missing.\n\n"
    )


def _finalize(
    *,
    request: ReadRequest,
    documents: dict[str, Document],
    roots: dict[str, _Leaf],
    leaves: dict[str, list[SynthesisNode]],
    leaf_failures: dict[str, list[str]],
    skims: Sequence[_SkimResult],
    dropped_by_question: dict[str, int],
) -> list[QuestionResult]:
    nodes: dict[str, SynthesisNode] = {}
    for question_leaves in leaves.values():
        for node in question_leaves:
            nodes[node.node_id] = node
    for leaf in roots.values():
        for node in leaf.nodes:
            nodes[node.node_id] = node
        if leaf.node is not None:
            nodes[leaf.node.node_id] = leaf.node
    facts = build_fact_index(nodes)
    changed = _changed_documents(request, documents)
    abandoned = [skim for skim in skims if skim.gist is None]

    results: list[QuestionResult] = []
    for question in request.questions:
        question_id = question.question_id
        leaf = roots[question_id]
        gaps: list[str] = []
        citations: list[Citation] = []
        dropped_here = dropped_by_question.get(question_id, 0)
        if dropped_here:
            gaps.append(
                f"{dropped_here} finding(s) could not be located in the source; "
                "the answer may be incomplete"
            )
        if leaf.node is None:
            if leaves[question_id]:
                gaps.append("reading results could not be synthesized")
            elif leaf_failures[question_id]:
                gaps.append(
                    "a close-read result could not be used: "
                    + "; ".join(dict.fromkeys(leaf_failures[question_id]))
                )
            else:
                gaps.append("the material map found no relevant location")
            status = "unanswered"
            for failure in leaf_failures[question_id]:
                if failure not in gaps:
                    gaps.append(failure)
            results.append(
                QuestionResult(
                    question_id=question_id,
                    status=status,
                    answer="",
                    citations=(),
                    gaps=tuple(gaps),
                )
            )
            continue
        node = leaf.node
        status = node.status
        answer = "" if status == "unanswered" else node.answer
        gaps.extend(node.gaps)
        for failure in leaf_failures[question_id]:
            gaps.append(f"some excerpts were not read: {failure}")
        spans = [] if status == "unanswered" else answer_spans(node, facts)
        for span in spans:
            document = documents.get(span.document)
            if document is None or not (0 <= span.start < span.end <= document.size):
                gaps.append(
                    f"citation {span.document}:{span.start}-{span.end} is invalid"
                )
                continue
            if span.document in changed:
                gaps.append(f"source {span.document} changed during the run")
                continue
            citations.append(
                Citation(
                    document=span.document,
                    line_start=document.line_number(span.start),
                    line_end=document.line_number(max(span.start, span.end - 1)),
                    start_byte=span.start,
                    end_byte=span.end,
                )
            )
        if abandoned:
            gaps.append(
                "some material could not be read (provider failure); the answer may be incomplete"
            )
            if status == "answered":
                status = "partial"
        if status == "answered" and gaps:
            status = "partial"
        results.append(
            QuestionResult(
                question_id=question_id,
                status=status,
                answer=answer,
                citations=tuple(citations),
                gaps=tuple(dict.fromkeys(gaps)),
            )
        )
    return results


def _changed_documents(
    request: ReadRequest, documents: dict[str, Document]
) -> set[str]:
    """Re-read each source once and report documents whose bytes changed."""
    changed: set[str] = set()
    for ref in request.documents:
        try:
            data = ref.path.read_bytes()
        except OSError:
            changed.add(ref.name)
            continue
        if hashlib.sha256(data).hexdigest() != documents[ref.name].sha256:
            changed.add(ref.name)
    return changed


__all__ = [
    "Citation",
    "QuestionResult",
    "ReadResult",
    "RunMetrics",
    "run_read",
]
