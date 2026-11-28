"""Line-numbered views over exact byte ranges.

The model only ever sees view-local segment ids (``<id>: content``); the program
owns the mapping back to document bytes. Disjoint excerpts are separated by
explicit markers so the model cannot read a gap as contiguous text.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .documents import Document, Span


@dataclass(frozen=True)
class ViewLine:
    index: int
    document: str
    line: int
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class View:
    lines: tuple[ViewLine, ...]
    ranges: tuple[Span, ...]
    documents: tuple[str, ...]
    rendered: str

    def render(self) -> str:
        return self.rendered

    @property
    def byte_size(self) -> int:
        return len(self.rendered.encode("utf-8"))

    def segment(self, index: int) -> ViewLine | None:
        if 1 <= index <= len(self.lines):
            return self.lines[index - 1]
        return None

    def line(self, number: int) -> ViewLine | None:
        """First segment on a document line number (display/remap helper).

        Do not use this to validate model evidence: with several documents in one
        view the first match is arbitrary. ``line_matches`` exposes the ambiguity.
        """
        matches = self.line_matches(number)
        return matches[0] if matches else None

    def line_matches(self, number: int) -> tuple[ViewLine, ...]:
        """Every segment rendered from document line ``number`` (may be ambiguous)."""
        return tuple(entry for entry in self.lines if entry.line == number)

    def resolve(self, index: int) -> ViewLine | None:
        """Resolve a view-local id, then an unambiguous document line.

        The contract is the view-local id. A document line number is only a
        compatibility fallback when it matches exactly one rendered segment; an
        ambiguous match is rejected rather than silently grounding a claim on the
        wrong document.
        """
        segment = self.segment(index)
        if segment is not None:
            return segment
        matches = self.line_matches(index)
        return matches[0] if len(matches) == 1 else None

    def segments_between(self, start_id: int, end_id: int) -> tuple[ViewLine, ...]:
        if end_id < start_id:
            return ()
        return tuple(line for line in self.lines if start_id <= line.index <= end_id)


def build_view(documents: Mapping[str, Document], ranges: Sequence[Span]) -> View:
    """Assemble a view from exact spans (line-aligned ranges in practice)."""
    usable = [span for span in ranges if span.end > span.start]
    if not usable:
        raise ValueError("a view needs at least one non-empty range")
    lines: list[ViewLine] = []
    blocks: list[tuple[str, Span]] = []
    segment_index = 1
    for span in usable:
        document = documents[span.document]
        if span.end > document.size:
            raise ValueError(
                f"span {span} exceeds document {span.document!r} ({document.size} bytes)"
            )
        rendered: list[str] = []
        first = document.line_index(span.start)
        last = document.line_index(max(span.start, span.end - 1))
        for line_index in range(first, last + 1):
            line_start, line_end = document.line_bounds(line_index)
            start = max(line_start, span.start)
            end = min(line_end, span.end)
            if end <= start:
                continue
            piece = document.data[start:end]
            # Keep "\r" (it is content); drop only the "\n" that separates lines.
            display = piece.decode("utf-8").rstrip("\n")
            lines.append(
                ViewLine(
                    index=segment_index,
                    document=span.document,
                    line=line_index + 1,
                    start=start,
                    end=end,
                    text=display,
                )
            )
            rendered.append(f"{segment_index}: {display}")
            segment_index += 1
        blocks.append(("\n".join(rendered), span))

    pieces: list[str] = []
    for position, (block, span) in enumerate(blocks):
        if position == 0:
            pieces.append(f"--- excerpt from file: {span.document} ---")
        else:
            previous = blocks[position - 1][1]
            if previous.document != span.document:
                pieces.append(f"--- excerpt from next file: {span.document} ---")
            else:
                pieces.append("--- next excerpt (continuity not implied) ---")
        pieces.append(block)

    return View(
        lines=tuple(lines),
        ranges=tuple(usable),
        documents=tuple(dict.fromkeys(span.document for span in usable)),
        rendered="\n".join(pieces),
    )


def render_question_header(
    *,
    question: str,
    kind: str,
    task_context: str,
    incomplete: bool = False,
    unread: str = "",
) -> str:
    header = f"Context:\n{task_context.strip()}\n\n" if task_context.strip() else ""
    note = (
        "Note: some relevant excerpts were omitted to fit the reading context window "
        "or the remaining reading time. Answer only from the text shown, and state what "
        "appears to be missing.\n\n"
        if incomplete
        else ""
    )
    return f"{header}{unread}{note}Question [{kind}]:\n{question}\n\nText:\n"


__all__ = ["View", "ViewLine", "build_view", "render_question_header"]
