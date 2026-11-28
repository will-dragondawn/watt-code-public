"""Model-window-sized chunk planning.

The old reading agent used a 32K context cap; this experiment sizes chunks from
the configured model window instead, so a 10 MiB submission is a handful of
chunks rather than hundreds. Splits land on line boundaries and never split a
UTF-8 code point.
"""

from __future__ import annotations

from .config import Settings, chunk_bytes_for
from .documents import Document, Span


def effective_chunk_bytes(document: Document, settings: Settings) -> int:
    """Chunk bytes after accounting for the rendered per-line id prefix."""
    if document.line_count == 0 or document.size == 0:
        return chunk_bytes_for(settings)
    prefix_bytes = len(str(document.line_count)) + 2  # "<id>: "
    average_line_bytes = document.size / document.line_count
    lines_per_byte = prefix_bytes / max(1.0, average_line_bytes)
    return chunk_bytes_for(settings, lines_per_byte=lines_per_byte)


def view_share(document: Document, span: Span, settings: Settings) -> float:
    """The part of one model view that ``span`` takes, line id prefixes included."""
    return span.size / effective_chunk_bytes(document, settings)


def split_document(document: Document, *, chunk_bytes: int) -> list[Span]:
    """Split one document into contiguous line-aligned spans."""
    if document.size == 0:
        return []
    return split_span(document, Span(document.name, 0, document.size), chunk_bytes)


def split_span(document: Document, span: Span, chunk_bytes: int) -> list[Span]:
    """Split one span into line-aligned pieces no larger than ``chunk_bytes``."""
    limit = max(1_024, chunk_bytes)
    spans: list[Span] = []
    start = span.start
    while start < span.end:
        if span.end - start <= limit:
            spans.append(Span(document.name, start, span.end))
            break
        cut = _line_cut(document, start, start + limit)
        spans.append(Span(document.name, start, cut))
        start = cut
    return spans


def _line_cut(document: Document, start: int, limit: int) -> int:
    """Largest newline boundary in ``(start, limit]``; fall back to UTF-8 safe.

    A single line longer than a chunk is split at a code-point boundary, since a
    partial line cannot be avoided. The view layer still reports correct line
    numbers for both pieces.
    """
    window = document.data[start:limit]
    newline = window.rfind(b"\n")
    if newline > 0:
        return start + newline + 1
    # No newline fits: cut at the largest UTF-8 boundary at or before the limit.
    cut = limit
    while cut > start and (document.data[cut] & 0xC0) == 0x80:
        cut -= 1
    return max(start + 1, cut)


__all__ = ["effective_chunk_bytes", "split_document", "split_span", "view_share"]
