"""Deterministic fake structured model for offline pipeline tests.

It speaks the same callable shape as ``model_client.StructuredModel`` but derives
its output from the rendered prompt, so tests exercise the real chunking, view,
selection, validation and synthesis code without a provider. Useful behaviours
are injected through small hooks (rate limits, failures, bad citation keys).
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from collections.abc import Callable
from typing import Any

from semantic_service.reading.schemas import (
    FactDraft,
    GistFinding,
    GistOutput,
    ReadingDraft,
)
from semantic_service.reading.types import Usage

_LINE = re.compile(r"^(\d+): (.*)$", re.MULTILINE)
# The question follows the text, so it can be the last thing in the prompt.
_QUESTION = re.compile(r"Question \[explain\]:\n(.*?)(?:\n\n|\Z)", re.DOTALL)
_CHILD_KEY = re.compile(r"^  \[([^\]]+)\] (.*)$", re.MULTILINE)
_CHILD_ANSWER = re.compile(r"^answer: (.*)$", re.MULTILINE)


class FakeStructured:
    def __init__(
        self,
        *,
        answers: dict[str, str] | None = None,
        needles: dict[str, str | tuple[str, ...]] | None = None,
        delay: float = 0.0,
        fail_skim: Callable[[str, int], Exception | None] | None = None,
        bad_citation: bool | int = False,
        wide_findings: bool = False,
        dropped_findings: int = 0,
        usage: Usage | None = None,
        cite_all: bool = False,
    ) -> None:
        self.answers = answers or {}
        self.needles: dict[str, tuple[str, ...]] = {
            question: (value,) if isinstance(value, str) else tuple(value)
            for question, value in (needles or {}).items()
        }
        self.delay = delay
        self.fail_skim = fail_skim
        self.bad_citation = bad_citation
        self.leaf_calls = 0
        self.wide_findings = wide_findings
        self.dropped_findings = dropped_findings
        # Not in v2: one fact per matching line instead of the first match only,
        # so an answer can rest on several places.
        self.cite_all = cite_all
        self.usage = usage or Usage(input_tokens=10, output_tokens=5)
        self.calls: list[dict[str, Any]] = []
        self.attempts: Counter[str] = Counter()

    async def __call__(
        self,
        schema: type,
        messages: list[dict[str, str]],
        validation_context: dict[str, Any] | None = None,
    ) -> tuple[Any, Usage]:
        human = next(
            (
                message["content"]
                for message in reversed(messages)
                if isinstance(message["content"], str)
                and any(
                    marker in message["content"]
                    for marker in ("Text part:", "Text:", "Child reading results:")
                )
            ),
            "",
        )
        human = str(human)
        kind = (
            "merge"
            if "Child reading results:" in human
            else ("skim" if "Text part:" in human else "leaf")
        )
        unit = _unit_marker(human, kind)
        self.attempts[unit] += 1
        self.calls.append(
            {
                "kind": kind,
                "unit": unit,
                "attempt": self.attempts[unit],
                "bytes": len(human.encode()),
            }
        )
        if self.delay:
            await asyncio.sleep(self.delay)
        if kind == "skim" and self.fail_skim is not None:
            failure = self.fail_skim(human, self.attempts[unit])
            if failure is not None:
                raise failure
        if schema is GistOutput:
            return self._gist(human, validation_context), self.usage
        return self._draft(human, kind), self.usage

    # -- handlers ---------------------------------------------------------

    def _gist(self, human: str, context: dict[str, Any] | None) -> GistOutput:
        findings: list[GistFinding] = []
        line_ids = [int(line_id) for line_id, _ in _LINE.findall(human)]
        last_id = max(line_ids) if line_ids else 1
        for line_id, text in _LINE.findall(human):
            for question_text, needles in self.needles.items():
                matched = next((needle for needle in needles if needle in text), None)
                if matched is None:
                    continue
                index = next(
                    (
                        position + 1
                        for position, candidate in enumerate(self.answers)
                        if candidate == question_text
                    ),
                    None,
                )
                findings.append(
                    GistFinding(
                        ids=(1, last_id)
                        if self.wide_findings
                        else (int(line_id), int(line_id)),
                        question_index=index,
                        note=f"contains {matched}",
                    )
                )
                break
        for _ in range(self.dropped_findings):
            # An id outside the rendered view: the finding exists but cannot be
            # mapped to a source range, which must surface as a coverage gap.
            findings.append(
                GistFinding(ids=(999999, 999999), question_index=1, note="unmappable")
            )
        return GistOutput(gist="part of the document", findings=tuple(findings))

    def _draft(self, human: str, kind: str) -> ReadingDraft:
        if kind == "merge":
            answers = _CHILD_ANSWER.findall(human)
            child_facts = _CHILD_KEY.findall(human)
            if not child_facts:
                return ReadingDraft(status="unanswered", gaps=("no child facts",))
            answer = answers[0] if answers else child_facts[0][1]
            return ReadingDraft(
                facts=(
                    FactDraft(
                        id="m1",
                        text="; ".join(text for _, text in child_facts),
                        support_ids=tuple(key for key, _ in child_facts),
                    ),
                ),
                answer=answer,
                answer_fact_ids=("m1",),
                status="answered",
            )
        question = _QUESTION.search(human)
        question_text = question.group(1).strip() if question else ""
        wanted = self.needles.get(question_text, ())
        lines = [(int(line_id), text) for line_id, text in _LINE.findall(human)]
        self.leaf_calls += 1
        bad_now = self.bad_citation is True or (
            isinstance(self.bad_citation, int)
            and self.bad_citation > 0
            and self.leaf_calls <= self.bad_citation
        )
        if bad_now:
            return ReadingDraft(
                facts=(
                    FactDraft(id="f1", text="unsupported", support_ids=("999999",)),
                ),
                answer="unsupported",
                answer_fact_ids=("f1",),
                status="answered",
            )
        if not wanted:
            return ReadingDraft(status="unanswered", gaps=("nothing relevant here",))
        if self.cite_all:
            found = [
                (line_id, text)
                for line_id, text in lines
                if any(needle in text for needle in wanted)
            ]
            if found:
                return ReadingDraft(
                    facts=tuple(
                        FactDraft(
                            id=f"f{position}",
                            text=text.strip(),
                            support_ids=(str(line_id),),
                        )
                        for position, (line_id, text) in enumerate(found, 1)
                    ),
                    answer=self.answers.get(question_text, found[0][1]),
                    answer_fact_ids=tuple(
                        f"f{position}" for position in range(1, len(found) + 1)
                    ),
                    status="answered",
                )
        for line_id, text in lines:
            matched = next((needle for needle in wanted if needle in text), None)
            if matched is not None:
                answer = self.answers.get(question_text, matched)
                return ReadingDraft(
                    facts=(
                        FactDraft(
                            id="f1", text=text.strip(), support_ids=(str(line_id),)
                        ),
                    ),
                    answer=answer,
                    answer_fact_ids=("f1",),
                    status="answered",
                )
        return ReadingDraft(status="unanswered", gaps=("not in this excerpt",))


def _unit_marker(human: str, kind: str) -> str:
    """Stable identity for one chunk/batch, used to script failures."""
    if kind == "merge":
        return "merge"
    lines = _LINE.findall(human)
    return "|".join(text for _, text in lines[:1]) or human[:40]


__all__ = ["FakeStructured"]
