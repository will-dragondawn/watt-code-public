"""Skim map and reading-result schemas, prompts and validation.

Copied (not imported) from the reading agent's ``skim.py``/``synthesis.py`` and
trimmed to this experiment: no handle following, extract products, persistence or
budget ledger. What remains is the accuracy machinery — grounded facts with
program-checked evidence keys, and bottom-up N-ary synthesis.

Leaf close-reads and merge nodes produce the same bounded reading result: facts,
each citing the input keys it rests on, plus an answer that cites this output's
own facts. The program maps leaf keys to exact bytes and namespaces fact ids; the
model never invents a global id.
"""

from __future__ import annotations

import math
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, model_validator

from .documents import Span, merge_spans
from .views import View

SkimPromptVersion = "reading-v2-skim-v1"
LeafPromptVersion = "reading-v2-leaf-v1"
MergePromptVersion = "reading-v2-merge-v1"

SKIM_SYSTEM = """You are skimming one part of a longer document to build a map.

The text is shown as numbered lines: <id>: content. Cite the id at the start
of the line.
Always fill `gist` with one short sentence describing what this part is about.
Do not answer the questions and do not restate exact values.
For every passage that carries something a later answer will need, add a finding
with:
- the exact id range as `ids: [start_id, end_id]`, using the ids shown
  (the two endpoints, not every id in between);
- `question_index`: the 1-based number of that question, or null if the
  connection depends on another part and cannot yet be assigned;
- a short note of what it is and why it matters.
Use only the outer question numbers, not numbered subparts inside a question.
Include intermediate facts, not only passages that state the answer directly:
object identities and names, definitions, units, dates, counts, conditions,
exceptions, precedence/override relations, negations, contradictions, and facts
needed to connect this part with another part or file. An identity or group
membership can connect an unfamiliar name here to the question in another
document: retain its range even when this part alone cannot establish that link.
A finding without `question_index` remains a possible dependency for every
question; it is not discarded. Put merely topical or clearly irrelevant content
in the gist only, with no finding. Do not turn every passage into a finding.
Use `cross_chunk_dependencies` for relationships that span parts.
If this part contributes nothing, return an empty findings list; never invent
content."""

LEAF_SYSTEM = """You are reading one bounded part of the evidence for the original question.
Retain useful partial facts: identities, definitions, units, conditions,
exceptions, precedence and contradictions. Combine redundancy; omit irrelevance.
If this excerpt has no relevant facts, return facts: []; do not invent a contribution.
Only numbered source text supports facts. Unnumbered headings/separators are view
metadata; never cite neighboring lines for them. Local silence is not file-wide
absence. Put missing inputs in gaps, not facts.

Text lines have keys `<id>: content`. Each fact's support_ids must cite those
input line keys, never another output fact id. The ids restart at 1 for every
input view; never use document line numbers or ids from another view. If an id is
not visible in this input, do not cite it. answer_fact_ids names facts[].id
from THIS output. Cite all premises directly for an inference. The program maps
keys to exact bytes; do not emit offsets or attempt byte-for-byte extraction.

Return ReadingDraft. `answer` is a STRING in the question's requested format
(JSON-only means serialized JSON, no prose/fences). Keep partial facts even if
that format cannot express a partial answer: then leave answer empty.
Keep every requested output detail (names, values, qualifiers) in answer itself,
not only in facts/citations. Concision must not remove requested information.
Each facts entry has exactly id, text, support_ids; no extra fields such as type.
Status: answered = all requested determinations supported; partial = useful facts
but unresolved determinations; unanswered = no useful facts. A conflicting or
unknown requested value requires partial and a gap, even if described correctly.
An answered result MUST define at least one entry in facts[]; answer_fact_ids may
only reference fact ids defined in this same reply.
Keep gaps as SHORT missing items, not sentences repeating the question. They
refer only to THIS INPUT; never make missing-information commentary into facts.
compression_limited means necessary facts were lost to the OUTPUT limit, not
missing input or pending batches."""

MERGE_SYSTEM = """You synthesize bounded reading results for the ORIGINAL question.
Use supplied facts only; child answers are provisional. Resolve gaps with
complementary facts. Preserve scope, units, negation, conditions, exceptions,
precedence, identity/version and unresolved contradictions. Order or repetition
never decides which claim wins. Recheck every inference's premises: without
subject/membership/condition evidence, retain a conditional rule, not a conclusion.

Compact aggressively into fewer brief facts. Combine redundancy and premises
subsumed by a derived fact, retaining all their support keys. The result must be
materially smaller than its inputs so the next merge can fit.
Each fact's support_ids copies FULL bracketed INPUT keys, never IDs in THIS
output. Cite every premise directly. answer_fact_ids names ALL output facts
needed for the answer, including identity links and applicability conditions.
Recompute gaps; sibling facts can resolve a child's local absence.

Return ReadingDraft. `answer` is a STRING in the question's requested format
(JSON-only means serialized JSON, no prose/fences). Keep partial facts even if
that format cannot express a partial answer: then leave answer empty.
Keep every requested output detail (names, values, qualifiers) in answer itself,
not only in facts/citations. Concision must not remove requested information.
Each facts entry has exactly id, text, support_ids; no extra fields such as type.
Status: answered = all requested determinations supported; partial = useful facts
but unresolved determinations; unanswered = no useful facts. A conflicting or
unknown requested value requires partial and a gap, even if described correctly.
An answered result MUST define at least one entry in facts[]; answer_fact_ids may
only reference fact ids defined in this same reply.
Keep gaps as SHORT missing items, not sentences repeating the question. They
refer only to THIS INPUT; never make missing-information commentary into facts.
compression_limited means necessary facts were lost to the OUTPUT limit, not
missing input or pending batches."""


class GistFinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    # A plain list, not ``tuple[int, int]``: DeepSeek strict tool schemas reject
    # minItems/maxItems, so those are stripped for that provider only. OpenRouter
    # keeps the two-item constraint, which its schema accepts and the model uses.
    ids: list[int] = Field(min_length=2, max_length=2)
    question_index: int | None = None
    note: str

    @model_validator(mode="before")
    @classmethod
    def normalize_id_list(cls, data: Any) -> Any:
        """Accept a one-line id or a contiguous run as a start/end range.

        DeepSeek strict schemas reject ``minItems``/``maxItems``, so the native
        model sometimes lists every id in a range (``[4, 5, 6]``) instead of the
        two endpoints. Collapse a strictly increasing contiguous run to its
        endpoints. A non-contiguous list is not a range and is still rejected.
        """
        if not isinstance(data, dict):
            return data
        ids = data.get("ids")
        if not isinstance(ids, (list, tuple)) or not ids:
            return data
        if len(ids) == 1:
            return {**data, "ids": [ids[0], ids[0]]}
        if len(ids) > 2 and all(
            isinstance(left, int) and isinstance(right, int) and right == left + 1
            for left, right in zip(ids, ids[1:])
        ):
            return {**data, "ids": [ids[0], ids[-1]]}
        return data

    @model_validator(mode="after")
    def ordered_range(self) -> GistFinding:
        if len(self.ids) != 2:
            raise ValueError("a finding needs exactly a start id and an end id")
        if self.ids[0] < 1 or self.ids[1] < self.ids[0]:
            raise ValueError(
                "finding range must be positive and end at or after its start"
            )
        return self


class GistOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    gist: str
    findings: tuple[GistFinding, ...] = ()
    cross_chunk_dependencies: str = ""

    @model_validator(mode="after")
    def references_are_in_this_input(self, info: ValidationInfo) -> GistOutput:
        context = info.context or {}
        for finding in self.findings:
            if "line_count" in context and finding.ids[1] > context["line_count"]:
                raise ValueError(
                    f"finding ids {finding.ids} must use the numbered line keys "
                    f"1..{context['line_count']}; sentences are not separate line IDs"
                )
            if (
                finding.question_index is not None
                and "question_count" in context
                and finding.question_index > context["question_count"]
            ):
                raise ValueError(
                    f"question_index {finding.question_index} must be "
                    f"1..{context['question_count']} or null"
                )
        return self


class FactDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    text: str
    support_ids: tuple[str, ...] = ()


ReadingStatus = Literal["answered", "partial", "unanswered"]
NodeKind = Literal["leaf", "merge"]


class ReadingDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    facts: tuple[FactDraft, ...] = ()
    answer: str = ""
    answer_fact_ids: tuple[str, ...] = ()
    status: ReadingStatus
    gaps: tuple[str, ...] = ()
    compression_limited: bool = False

    @model_validator(mode="after")
    def partial_answer_has_a_reason(self) -> ReadingDraft:
        if (
            self.status == "partial"
            and self.answer.strip()
            and not any(gap.strip() for gap in self.gaps)
            and not self.compression_limited
        ):
            raise ValueError(
                "A partial answer requires an explicit unresolved gap; "
                "use answered when all requested determinations are supported."
            )
        return self


_WIRE_UNSUPPORTED = frozenset({"minItems", "maxItems", "minLength", "maxLength"})
"""JSON Schema keywords DeepSeek strict tool schemas reject. Local Pydantic
validation still enforces the corresponding semantics."""


def tool_schema(
    schema: type[BaseModel], *, drop_limits: bool = False
) -> dict[str, Any]:
    """A provider-safe tool schema with every object property required.

    Why this exists: a Pydantic model with defaults renders optional properties.
    If a model omits ``facts`` entirely, parsing then fills in ``[]`` and the
    missing-evidence failure looks like a legitimate empty result. Requiring every
    property makes an omission a schema violation instead. Local validators still
    decide whether an *explicit* empty list is acceptable.

    ``drop_limits`` removes keywords the native DeepSeek strict mode rejects
    (minItems/maxItems/minLength/maxLength). OpenRouter keeps them: they guide the
    model's shape even though they are only enforced by local validation.
    """
    raw = schema.model_json_schema()
    definitions = raw.pop("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                name = str(node["$ref"]).rsplit("/", 1)[-1]
                if name not in definitions:
                    raise ValueError(f"unresolved schema reference {node['$ref']!r}")
                merged = dict(definitions[name])
                merged.update(
                    {
                        key: value
                        for key, value in node.items()
                        if key not in ("$ref", "default")
                    }
                )
                return resolve(merged)
            out: dict[str, Any] = {}
            for key, value in node.items():
                if (drop_limits and key in _WIRE_UNSUPPORTED) or key == "default":
                    continue
                out[key] = resolve(value)
            if out.get("type") == "object" and isinstance(out.get("properties"), dict):
                out["required"] = list(out["properties"])
                out["additionalProperties"] = False
            return out
        if isinstance(node, list):
            return [resolve(item) for item in node]
        return node

    resolved = resolve(raw)
    if not isinstance(resolved, dict):
        raise ValueError("a tool schema must be an object")
    return resolved


class CommittedFact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    text: str
    support_keys: tuple[str, ...] = ()
    ranges: tuple[Span, ...] = ()


class SynthesisNode(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    node_id: str
    question_id: str
    kind: NodeKind
    status: ReadingStatus
    answer: str = ""
    facts: tuple[CommittedFact, ...] = ()
    answer_fact_keys: tuple[str, ...] = ()
    child_ids: tuple[str, ...] = ()
    gaps: tuple[str, ...] = ()
    compression_limited: bool = False


@dataclass(frozen=True)
class DraftValidation:
    facts: tuple[CommittedFact, ...]
    answer_fact_keys: tuple[str, ...]
    status: ReadingStatus
    answer: str
    gaps: tuple[str, ...]
    compression_limited: bool
    invalid_notes: tuple[str, ...]
    grounded: bool


def validate_leaf_draft(
    *, node_id: str, draft: ReadingDraft, view: View
) -> DraftValidation:
    """Validate a leaf draft against its view; never accept an unknown key."""
    notes: list[str] = []
    facts: list[CommittedFact] = []
    local_to_key: dict[str, str] = {}
    seen_local: set[str] = set()
    for item in draft.facts:
        local = item.id.strip()
        if not local:
            notes.append("dropped a fact with an empty id")
            continue
        if local in seen_local:
            notes.append(f"dropped duplicate fact id {local!r}")
            continue
        text = item.text.strip()
        if not text:
            notes.append(f"dropped empty fact {local!r}")
            continue
        supports: list[str] = []
        spans: list[Span] = []
        for raw in item.support_ids:
            try:
                index = int(str(raw).strip())
            except TypeError, ValueError:
                index = -1
            segment = view.segment(index)
            if segment is None:
                # Some models cite the document's own line number instead of the
                # view-local id. Accept that only when exactly one rendered line
                # matches: across several documents the same line number can occur
                # more than once, and guessing would ground a claim on the wrong
                # text while still passing the byte audit.
                matches = view.line_matches(index)
                if len(matches) == 1:
                    segment = matches[0]
                elif len(matches) > 1:
                    notes.append(
                        f"fact {local!r}: evidence key {raw!r} matches "
                        f"{len(matches)} rendered lines and is ambiguous; rejected"
                    )
                    continue
            if segment is None:
                notes.append(
                    f"fact {local!r}: evidence key {raw!r} is not in this view"
                )
                continue
            supports.append(str(segment.index))
            spans.append(Span(segment.document, segment.start, segment.end))
        if not supports:
            notes.append(f"dropped fact {local!r}: no valid evidence key")
            continue
        seen_local.add(local)
        key = f"{node_id}:{local}"
        local_to_key[local] = key
        facts.append(
            CommittedFact(
                key=key,
                text=text,
                support_keys=tuple(dict.fromkeys(supports)),
                ranges=tuple(merge_spans(spans)),
            )
        )
    answer_keys = _resolve_answer_keys(draft.answer_fact_ids, local_to_key, notes)
    status = draft.status
    grounded = bool(answer_keys)
    if (
        status == "answered" or (status == "partial" and draft.answer.strip())
    ) and not grounded:
        notes.append("the answer had no valid supporting facts and was not grounded")
        status = "unanswered"
    elif status == "partial" and not facts:
        status = "unanswered"
    elif status == "answered" and (notes or any(gap.strip() for gap in draft.gaps)):
        status = "partial"
    return DraftValidation(
        facts=tuple(facts),
        answer_fact_keys=answer_keys,
        status=status,
        answer=draft.answer,
        gaps=tuple(item for item in draft.gaps if item),
        compression_limited=draft.compression_limited,
        invalid_notes=tuple(notes),
        grounded=grounded,
    )


def validate_merge_draft(
    *, node_id: str, draft: ReadingDraft, input_facts: Mapping[str, CommittedFact]
) -> DraftValidation:
    notes: list[str] = []
    facts: list[CommittedFact] = []
    local_to_key: dict[str, str] = {}
    seen_local: set[str] = set()
    for item in draft.facts:
        local = item.id.strip()
        if not local:
            notes.append("dropped a fact with an empty id")
            continue
        if local in seen_local:
            notes.append(f"dropped duplicate fact id {local!r}")
            continue
        text = item.text.strip()
        if not text:
            notes.append(f"dropped empty fact {local!r}")
            continue
        valid_supports = [raw for raw in item.support_ids if raw in input_facts]
        for raw in item.support_ids:
            if raw not in input_facts:
                notes.append(
                    f"fact {local!r}: unknown or cross-question fact key {raw!r}"
                )
        if not valid_supports:
            notes.append(f"dropped fact {local!r}: no valid input fact key")
            continue
        seen_local.add(local)
        key = f"{node_id}:{local}"
        local_to_key[local] = key
        facts.append(
            CommittedFact(
                key=key,
                text=text,
                support_keys=tuple(dict.fromkeys(valid_supports)),
            )
        )
    answer_keys = _resolve_answer_keys(draft.answer_fact_ids, local_to_key, notes)
    status = draft.status
    grounded = bool(answer_keys)
    if (
        status == "answered" or (status == "partial" and draft.answer.strip())
    ) and not grounded:
        notes.append("the answer had no valid supporting facts and was not grounded")
        status = "unanswered"
    elif status == "partial" and not facts:
        status = "unanswered"
    elif status == "answered" and (notes or any(gap.strip() for gap in draft.gaps)):
        status = "partial"
    return DraftValidation(
        facts=tuple(facts),
        answer_fact_keys=answer_keys,
        status=status,
        answer=draft.answer,
        gaps=tuple(item for item in draft.gaps if item),
        compression_limited=draft.compression_limited,
        invalid_notes=tuple(notes),
        grounded=grounded,
    )


def _normalized_id(value: str) -> str:
    """Loose identity for answer_fact_ids: ``1`` / ``f1`` / ``fact_1`` match.

    Program-owned id resolution only: the match must be unique among the fact ids
    defined in this same output, so a model's harmless naming variant is accepted
    without ever inventing a fact.
    """
    normalized = re.sub(r"[^a-z0-9]", "", value.strip().lower())
    return re.sub(r"^(?:fact|f)", "", normalized)


def _resolve_answer_keys(
    raw_ids: Sequence[str], local_to_key: Mapping[str, str], notes: list[str]
) -> tuple[str, ...]:
    by_normalized: dict[str, list[str]] = {}
    for local in local_to_key:
        by_normalized.setdefault(_normalized_id(local), []).append(local)
    keys: list[str] = []
    for raw in raw_ids:
        local_id = str(raw).strip()
        if local_id not in local_to_key:
            candidates = by_normalized.get(_normalized_id(local_id), [])
            local_id = candidates[0] if len(candidates) == 1 else ""
        if local_id not in local_to_key:
            notes.append(f"answer references unknown fact id {raw!r}")
            continue
        key = local_to_key[local_id]
        if key not in keys:
            keys.append(key)
    return tuple(keys)


def build_fact_index(nodes: Mapping[str, SynthesisNode]) -> dict[str, CommittedFact]:
    index: dict[str, CommittedFact] = {}
    for node in nodes.values():
        for fact in node.facts:
            if fact.key in index:
                raise ValueError(f"duplicate fact key {fact.key!r}")
            index[fact.key] = fact
    return index


def resolve_fact_ranges(
    fact: CommittedFact,
    facts: Mapping[str, CommittedFact],
    *,
    _seen: frozenset[str] = frozenset(),
) -> list[Span]:
    if fact.ranges:
        return list(fact.ranges)
    if fact.key in _seen:
        return []
    seen = _seen | {fact.key}
    spans: list[Span] = []
    for support in fact.support_keys:
        child = facts.get(support)
        if child is not None:
            spans.extend(resolve_fact_ranges(child, facts, _seen=seen))
    return spans


def answer_spans(node: SynthesisNode, facts: Mapping[str, CommittedFact]) -> list[Span]:
    spans: list[Span] = []
    for key in node.answer_fact_keys:
        fact = facts.get(key)
        if fact is not None:
            spans.extend(resolve_fact_ranges(fact, facts))
    return merge_spans(spans)


def make_leaf_node(
    *,
    node_id: str,
    question_id: str,
    validation: DraftValidation,
) -> SynthesisNode:
    return SynthesisNode(
        node_id=node_id,
        question_id=question_id,
        kind="leaf",
        status=validation.status,
        answer=validation.answer,
        facts=validation.facts,
        answer_fact_keys=validation.answer_fact_keys,
        gaps=validation.gaps,
        compression_limited=validation.compression_limited,
    )


def make_merge_node(
    *,
    node_id: str,
    question_id: str,
    validation: DraftValidation,
    child_ids: Sequence[str],
) -> SynthesisNode:
    return SynthesisNode(
        node_id=node_id,
        question_id=question_id,
        kind="merge",
        status=validation.status,
        answer=validation.answer,
        facts=validation.facts,
        answer_fact_keys=validation.answer_fact_keys,
        child_ids=tuple(child_ids),
        gaps=validation.gaps,
        compression_limited=validation.compression_limited,
    )


def make_incomplete_root(
    *,
    node_id: str,
    question_id: str,
    frontier: Sequence[SynthesisNode],
    reason: str,
) -> SynthesisNode:
    """A program-side root over preserved leaves; never claims an answer."""
    fact_keys: list[str] = []
    for node in frontier:
        for fact in node.facts:
            if fact.key not in fact_keys:
                fact_keys.append(fact.key)
    any_contribution = any(node.facts or node.answer for node in frontier)
    gaps = [f"synthesis incomplete: {reason}"]
    for node in frontier:
        for gap in node.gaps:
            if gap not in gaps:
                gaps.append(gap)
    return SynthesisNode(
        node_id=node_id,
        question_id=question_id,
        kind="merge",
        status="partial" if any_contribution else "unanswered",
        answer="",
        facts=(),
        answer_fact_keys=tuple(fact_keys),
        child_ids=tuple(node.node_id for node in frontier),
        gaps=tuple(gaps),
        compression_limited=any(node.compression_limited for node in frontier),
    )


def render_child(node: SynthesisNode) -> str:
    lines = [f"--- child {node.node_id} (status={node.status}, kind={node.kind}) ---"]
    if node.answer:
        lines.append(f"answer: {node.answer}")
    if node.facts:
        lines.append("facts:")
        for fact in node.facts:
            lines.append(f"  [{fact.key}] {fact.text}")
    if node.gaps:
        lines.append("gaps: " + "; ".join(node.gaps))
    if node.compression_limited:
        lines.append("compression_limited: true")
    return "\n".join(lines)


def build_merge_prompt(
    *, question: str, kind: str, task_context: str, children: Sequence[SynthesisNode]
) -> str:
    context = task_context.strip()
    header = f"Context:\n{context}\n\n" if context else ""
    fixed = (
        f"{header}Original question [{kind}]:\n{question}\n\nChild reading results:\n"
    )
    body = "\n\n".join(render_child(node) for node in children)
    return f"{fixed}{body}"


def _estimated_tokens(rendered_bytes: int, *, output_tokens: int) -> int:
    return math.ceil(max(0, rendered_bytes) * 0.6) + output_tokens


def pack_for_merge(
    *,
    frontier: Sequence[SynthesisNode],
    fixed_bytes: int,
    rendered_bytes: Mapping[str, int],
    context_limit: int,
    output_tokens: int,
) -> list[list[SynthesisNode]]:
    """Partition the frontier exactly once, grouping what fits one merge call."""
    groups: list[list[SynthesisNode]] = []
    current: list[SynthesisNode] = []
    current_bytes = 0

    def fits(extra_bytes: int) -> bool:
        return (
            _estimated_tokens(
                fixed_bytes + current_bytes + extra_bytes, output_tokens=output_tokens
            )
            <= context_limit
        )

    for node in frontier:
        size = max(0, int(rendered_bytes.get(node.node_id, 0)))
        if current and fits(size):
            current.append(node)
            current_bytes += size
            continue
        if current:
            groups.append(current)
            current = []
            current_bytes = 0
        if fits(size):
            current = [node]
            current_bytes = size
        else:
            groups.append([node])
    if current:
        groups.append(current)
    return groups


@dataclass(frozen=True)
class MergeAttempt:
    node: SynthesisNode | None
    reason: str = ""


@dataclass(frozen=True)
class ReductionOutcome:
    root: SynthesisNode | None
    frontier: tuple[SynthesisNode, ...]
    reason: str = ""


async def reduce_question(
    leaves: Sequence[SynthesisNode],
    *,
    pack: Callable[[Sequence[SynthesisNode]], list[list[SynthesisNode]]],
    merge_group: Callable[[Sequence[SynthesisNode]], Awaitable[MergeAttempt]],
) -> ReductionOutcome:
    """Reduce a question's leaf results to one root, or stop honestly."""
    frontier = list(leaves)
    if not frontier:
        return ReductionOutcome(None, (), "no_leaves")
    while len(frontier) > 1:
        groups = pack(frontier)
        if not any(len(group) >= 2 for group in groups):
            return ReductionOutcome(None, tuple(frontier), "merge_does_not_fit")
        next_frontier: list[SynthesisNode] = []
        for index, group in enumerate(groups):
            if len(group) == 1:
                next_frontier.append(group[0])
                continue
            attempt = await merge_group(group)
            if attempt.node is None:
                remaining = [node for rest in groups[index:] for node in rest]
                return ReductionOutcome(
                    None,
                    tuple([*next_frontier, *remaining]),
                    attempt.reason or "merge_failed",
                )
            next_frontier.append(attempt.node)
        if len(next_frontier) >= len(frontier):
            return ReductionOutcome(None, tuple(next_frontier), "no_progress")
        frontier = next_frontier
    return ReductionOutcome(frontier[0], tuple(frontier), "")


__all__ = [
    "CommittedFact",
    "DraftValidation",
    "FactDraft",
    "GistFinding",
    "GistOutput",
    "LEAF_SYSTEM",
    "LeafPromptVersion",
    "MERGE_SYSTEM",
    "MergeAttempt",
    "MergePromptVersion",
    "ReadingDraft",
    "ReductionOutcome",
    "SKIM_SYSTEM",
    "SkimPromptVersion",
    "SynthesisNode",
    "answer_spans",
    "build_fact_index",
    "build_merge_prompt",
    "make_incomplete_root",
    "make_leaf_node",
    "make_merge_node",
    "pack_for_merge",
    "reduce_question",
    "render_child",
    "resolve_fact_ranges",
    "validate_leaf_draft",
    "validate_merge_draft",
]
