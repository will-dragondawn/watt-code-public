"""One read request: local UTF-8 text documents and the questions to answer.

The caller checks the documents and the entry cap (``config.MAX_TOTAL_INPUT_BYTES``
by default) from file metadata before any content is read.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


class RequestError(ValueError):
    """The request cannot be served as written."""


@dataclass(frozen=True)
class DocumentRef:
    """One input document, resolved but not read."""

    name: str
    path: Path
    size_bytes: int

    def read_text(self) -> str:
        """Read the document after re-checking its declared size.

        The entry gate priced this document before any content was read; a file
        that changed size in between is refused rather than silently exceeding
        the cap.
        """
        actual = self.path.stat().st_size
        if actual != self.size_bytes:
            raise RequestError(
                f"document {self.name!r} changed size after the entry check "
                f"({self.size_bytes} -> {actual} bytes)"
            )
        try:
            return self.path.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RequestError(f"document {self.name!r} is not valid UTF-8") from exc


@dataclass(frozen=True)
class Question:
    question_id: str
    text: str
    kind: str = "explain"


@dataclass(frozen=True)
class ReadRequest:
    documents: tuple[DocumentRef, ...]
    questions: tuple[Question, ...]
    task_context: str = ""
    request_path: Path | None = None

    @property
    def total_bytes(self) -> int:
        return sum(document.size_bytes for document in self.documents)


__all__ = [
    "DocumentRef",
    "Question",
    "ReadRequest",
    "RequestError",
]
