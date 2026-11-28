"""In-memory source documents and exact byte spans.

The experiment reads local UTF-8 text into memory (the entry already capped the
total at 10 MiB). Every citation is a half-open byte span in one document; line
numbers are derived from the same bytes, never from model output.
"""

from __future__ import annotations

import bisect
import hashlib
from dataclasses import dataclass


@dataclass(frozen=True, order=True)
class Span:
    """A half-open ``[start, end)`` byte range in one document."""

    document: str
    start: int
    end: int

    @property
    def size(self) -> int:
        return self.end - self.start


@dataclass(frozen=True)
class Document:
    name: str
    data: bytes
    text: str
    line_starts: tuple[int, ...]
    sha256: str

    @classmethod
    def from_bytes(cls, name: str, data: bytes) -> Document:
        text = data.decode("utf-8")
        starts = [0]
        index = data.find(b"\n")
        while index >= 0:
            starts.append(index + 1)
            index = data.find(b"\n", index + 1)
        # A trailing newline starts an empty final line that is not content.
        if len(starts) > 1 and starts[-1] == len(data):
            starts.pop()
        return cls(
            name=name,
            data=data,
            text=text,
            line_starts=tuple(starts),
            sha256=hashlib.sha256(data).hexdigest(),
        )

    @property
    def line_count(self) -> int:
        return len(self.line_starts)

    @property
    def size(self) -> int:
        return len(self.data)

    def line_index(self, offset: int) -> int:
        """0-based line index containing ``offset``."""
        if offset < 0 or offset > len(self.data):
            raise ValueError(f"offset {offset} is outside document {self.name!r}")
        return max(0, bisect.bisect_right(self.line_starts, offset) - 1)

    def line_number(self, offset: int) -> int:
        """1-based line number containing ``offset``."""
        return self.line_index(offset) + 1

    def line_bounds(self, index: int) -> tuple[int, int]:
        """Byte bounds of a 0-based line, including its trailing newline."""
        if index < 0 or index >= self.line_count:
            raise IndexError(index)
        start = self.line_starts[index]
        end = (
            self.line_starts[index + 1]
            if index + 1 < self.line_count
            else len(self.data)
        )
        return start, end

    def line_span(self, index: int) -> Span:
        start, end = self.line_bounds(index)
        return Span(document=self.name, start=start, end=end)

    def expand(self, span: Span, *, lines: int) -> Span:
        """Grow a span by whole lines on both sides, clamped to the document."""
        if lines <= 0:
            return span
        first = max(0, self.line_index(span.start) - lines)
        last = min(
            self.line_count - 1, self.line_index(max(span.start, span.end - 1)) + lines
        )
        start, _ = self.line_bounds(first)
        _, end = self.line_bounds(last)
        return Span(document=self.name, start=start, end=max(end, span.end))

    def slice_text(self, span: Span) -> str:
        return self.data[span.start : span.end].decode("utf-8")


def merge_spans(spans: list[Span]) -> list[Span]:
    """Sort and merge overlapping or adjacent spans per document."""
    ordered = sorted(spans)
    merged: list[Span] = []
    for span in ordered:
        if merged:
            previous = merged[-1]
            if previous.document == span.document and span.start <= previous.end:
                merged[-1] = Span(
                    document=previous.document,
                    start=previous.start,
                    end=max(previous.end, span.end),
                )
                continue
        merged.append(span)
    return merged


__all__ = ["Document", "Span", "merge_spans"]
