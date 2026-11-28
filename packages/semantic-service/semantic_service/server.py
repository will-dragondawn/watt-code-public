"""The MCP layer: one function, ``ask``.

A compliant stateless service in the sense of F6.2 (official MCP SDK,
2026-07-28). ``ask`` checks the files, reads them (or the line sections asked for) with the
reading pipeline, and returns the answer with citations the program mapped and checked.
It has no deadline of its own: the caller's disconnect is what stops it.

Whatever this module writes (errors, the gap lines about failures, the usage
line, the log) carries no text a model provider returned and no value of the
config file.
"""

from __future__ import annotations

import asyncio
import datetime
import os
import stat
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Literal

import mcp_types as types
from mcp.server.lowlevel import Server
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import __version__, usage
from .reading.documents import Document, Span, merge_spans
from .reading.model import build_route
from .reading.model_client import StructuredModel
from .reading.pipeline import QuestionResult, ReadResult, run_read
from .reading.request import DocumentRef, Question, ReadRequest
from .settings import ServiceSettings

DESCRIPTION = (
    "Read the given files and answer one question about them, with citations. "
    "Use it when you need a conclusion and the answer is spread over the text or "
    "has no keyword to search for; use rg and read_file when you need the exact text."
)
NO_RESPONSE = "the model provider returned no usable response; nothing was answered"
INTERNAL_ERROR = "internal error in the semantic service; see its log"
STEP_FAILED = "a reading step failed; the answer may be incomplete"
# A file read by sections is read whole to count its lines; this bounds memory.
MAX_FILE_BYTES = 256 * 1024 * 1024
# The gaps v2 writes about failures; several of them quote an exception.
_FAILURE_GAPS = (
    "a close-read result could not be used: ",
    "some excerpts were not read: ",
    "some material could not be read (provider failure)",
    "reading results could not be synthesized",
    "synthesis incomplete: ",
    "invalid citations after repair",
)


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_start: int = Field(ge=1, description="First line to read, 1-based.")
    line_end: int | None = Field(
        default=None,
        ge=1,
        description="Last line to read, inclusive. Omit to read to the end of the file.",
    )


class File(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        description="Absolute path of an existing UTF-8 text file. Directories are not accepted."
    )
    sections: list[Section] | None = Field(
        default=None,
        description="Read only these line ranges. Omit to read the whole file. A citation's line_start and line_end can be passed back here.",
    )


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(
        min_length=1,
        description="One question in plain language. Say what you want to know, not which words to look for.",
    )
    files: list[File] = Field(min_length=1, description="The files to read.")


class Citation(BaseModel):
    path: str = Field(description="One of the paths you passed.")
    line_start: int = Field(
        ge=1, description="First line, 1-based, counted in the whole file."
    )
    line_end: int = Field(ge=1, description="Last line, inclusive.")


class Answer(BaseModel):
    status: Literal["answered", "partial", "unanswered"] = Field(
        description="answered: fully supported by the files. partial: usable, but see gaps. unanswered: the files do not say."
    )
    answer: str = Field(description="The conclusion; empty when unanswered.")
    citations: list[Citation] = Field(
        description="Where the answer comes from. Read those lines with read_file when you need the original wording."
    )
    gaps: list[str] = Field(
        description="What could not be determined or could not be read."
    )


class AskError(Exception):
    """A refused or failed ``ask``; the text is one of the fixed templates."""


def _stat_files(files: list[File]) -> list[os.stat_result]:
    """R3 without reading any content: absolute, existing, regular, no file twice."""
    found: list[os.stat_result] = []
    seen: dict[str, int] = {}
    for index, file in enumerate(files):
        path = file.path
        if not os.path.isabs(path):
            raise AskError(f"files[{index}].path is not an absolute path: {path}")
        try:
            status = os.stat(path)
        except FileNotFoundError, NotADirectoryError:
            raise AskError(f"files[{index}].path does not exist: {path}") from None
        except OSError:
            raise AskError(f"files[{index}].path cannot be read: {path}") from None
        if not stat.S_ISREG(status.st_mode):
            raise AskError(f"files[{index}].path is not a regular file: {path}")
        first = seen.setdefault(os.path.realpath(path), index)
        if first != index:
            raise AskError(f"files[{index}].path repeats files[{first}].path: {path}")
        for number, section in enumerate(file.sections or ()):
            if section.line_end is not None and section.line_end < section.line_start:
                raise AskError(
                    f"files[{index}].sections[{number}] ends before it starts: "
                    f"{section.line_start}-{section.line_end}"
                )
        found.append(status)
    return found


def selected_spans(index: int, file: File, data: bytes) -> list[Span]:
    """R3a: the byte spans of a file's sections, merged; the whole file without any."""
    try:
        document = Document.from_bytes(file.path, data)
    except UnicodeDecodeError:
        raise AskError(f"files[{index}].path is not valid UTF-8: {file.path}") from None
    if not file.sections:
        return [Span(file.path, 0, len(data))]
    spans = []
    for number, section in enumerate(file.sections):
        if section.line_start > document.line_count:
            raise AskError(
                f"files[{index}].sections[{number}] starts at line "
                f"{section.line_start}, but the file has {document.line_count} "
                f"lines: {file.path}"
            )
        last = min(section.line_end or document.line_count, document.line_count)
        spans.append(
            Span(
                file.path,
                document.line_bounds(section.line_start - 1)[0],
                document.line_bounds(last - 1)[1],
            )
        )
    return merge_spans(spans)


def _read_files(
    files: list[File],
) -> tuple[tuple[DocumentRef, ...], dict[str, list[Span]], dict[str, bytes]]:
    """Each file read once: the spans, the prompts and the citations share the bytes."""
    documents = []
    sections = {}
    contents = {}
    for index, file in enumerate(files):
        try:
            data = Path(file.path).read_bytes()
        except OSError:
            raise AskError(f"files[{index}].path cannot be read: {file.path}") from None
        sections[file.path] = selected_spans(index, file, data)
        contents[file.path] = data
        documents.append(
            DocumentRef(name=file.path, path=Path(file.path), size_bytes=len(data))
        )
    return tuple(documents), sections, contents


def _citations(question: QuestionResult) -> list[Citation]:
    """Sorted by path and line; overlapping or adjacent ranges of a file become one."""
    merged: list[Citation] = []
    for item in sorted(
        question.citations, key=lambda c: (c.document, c.line_start, c.line_end)
    ):
        last = merged[-1] if merged else None
        if (
            last is not None
            and last.path == item.document
            and item.line_start <= last.line_end + 1
        ):
            last.line_end = max(last.line_end, item.line_end)
        else:
            merged.append(
                Citation(
                    path=item.document,
                    line_start=item.line_start,
                    line_end=item.line_end,
                )
            )
    return merged


def _answer(result: ReadResult) -> Answer:
    """R5 and R6: v2's result as the contract's ``Answer``."""
    question = result.questions[0]
    abandoned = result.metrics.abandoned
    unread = sum(1 for item in abandoned if item["stage"] == "skim")
    # A failed step's reason can quote the provider; none of it may get out.
    reasons = {str(item["reason"]).partition(": ")[2] for item in abandoned}
    gaps = [
        gap
        for gap in question.gaps
        if not gap.startswith(_FAILURE_GAPS) and gap not in reasons
    ]
    if unread:
        gaps.append(
            f"{unread} of {result.metrics.chunks} parts of the files could not be "
            "read; the answer may be incomplete"
        )
    if len(abandoned) > unread:
        gaps.append(STEP_FAILED)
    return Answer(
        # Not read is not the same as not there.
        status="partial" if abandoned else question.status,
        answer="" if question.status == "unanswered" else question.answer,
        citations=_citations(question),
        gaps=list(dict.fromkeys(gaps)),
    )


def build(settings: ServiceSettings, client: Any):
    """The service as an ASGI application; ``client`` is the process's one AsyncOpenAI."""
    route = build_route(settings.reading)

    async def ask(request: AskRequest) -> Answer:
        started = time.monotonic()
        record: dict[str, Any] = {
            "at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
            "ending": "error",
            "status": None,
            "files": [
                {
                    "path": file.path,
                    "sections": [[s.line_start, s.line_end] for s in file.sections]
                    if file.sections
                    else None,
                }
                for file in request.files
            ],
            "total_bytes": 0,
            "model": route.model,
            **dict.fromkeys(("chunks", "skim_calls", "close_read_calls", "merge_calls"), 0),
        }  # fmt: skip
        model = StructuredModel(
            client,
            route,
            timeout_ms=settings.reading.timeout_ms,
            max_output_tokens=settings.reading.max_output_tokens,
        )
        try:

            def over(total: int) -> AskError:
                return AskError(
                    f"the selected text totals {total} bytes, over the "
                    f"{settings.max_input_bytes}-byte limit; pass sections to "
                    "read part of a file"
                )

            # The first limit, from file sizes alone: nothing is read yet.
            total = 0
            for index, (file, status) in enumerate(
                zip(request.files, _stat_files(request.files))
            ):
                if not file.sections:
                    total += status.st_size
                elif status.st_size > MAX_FILE_BYTES:
                    raise AskError(
                        f"files[{index}] is {status.st_size} bytes, over the "
                        f"{MAX_FILE_BYTES}-byte limit for a file read by "
                        f"sections: {file.path}"
                    )
            record["total_bytes"] = total
            if total > settings.max_input_bytes:
                raise over(total)
            documents, sections, contents = _read_files(request.files)
            # The second limit, on what the sections select.
            total = sum(span.size for spans in sections.values() for span in spans)
            record["total_bytes"] = total
            if total > settings.max_input_bytes:
                raise over(total)
            if total == 0:
                raise AskError(
                    "nothing to read: the files or the selected sections are empty"
                )
            read_request = ReadRequest(
                documents=documents,
                questions=(
                    Question(question_id="q1", text=request.question, kind="explain"),
                ),
            )
            for key in ("chunks", "skim_calls", "close_read_calls", "merge_calls"):
                record[key] = None
            result = await run_read(
                read_request,
                settings.reading,
                call_structured=model,
                sections=sections,
                contents=contents,
            )
            metrics = result.metrics
            record.update(
                chunks=metrics.chunks,
                skim_calls=metrics.skim_calls,
                close_read_calls=metrics.close_read_calls,
                merge_calls=metrics.merge_calls,
            )
            if not model.responses:
                raise AskError(NO_RESPONSE)
            answer = _answer(result)
            record.update(ending="returned", status=answer.status)
            return answer
        except asyncio.CancelledError:
            record["ending"] = "disconnected"
            raise
        except AskError:
            raise
        except Exception:
            traceback.print_exc(file=sys.stderr)
            raise AskError(INTERNAL_ERROR) from None
        finally:
            known = [item for item in model.attempt_usage if item is not None]
            record.update(
                model=model.provider_model or route.model,
                attempts=len(model.attempt_usage),
                input_tokens=sum(item.input_tokens for item in known),
                cache_read_tokens=sum(item.cache_read_tokens for item in known),
                output_tokens=sum(item.output_tokens for item in known),
                wall_ms=round((time.monotonic() - started) * 1000),
            )
            usage.append(settings.directory, record)

    def failed(text: str) -> types.CallToolResult:
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=text)], is_error=True
        )

    async def list_tools(context, params) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name="ask",
                    description=DESCRIPTION,
                    input_schema=AskRequest.model_json_schema(),
                    output_schema=Answer.model_json_schema(),
                )
            ],
            ttl_ms=0,
            cache_scope="private",
        )

    async def call_tool(context, params) -> types.CallToolResult:
        if params.name != "ask":
            return failed(f"unknown function: {params.name}")
        try:
            request = AskRequest.model_validate(params.arguments or {})
        except ValidationError as error:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
                for item in error.errors(include_input=False)
            )
            return failed(f"invalid arguments: {problems}")
        try:
            answer = await ask(request)
        except AskError as error:
            return failed(str(error))
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=answer.answer)],
            structured_content=answer.model_dump(mode="json"),
        )

    served = Server(
        "semantic",
        title="Semantic reading",
        version=__version__,
        description="Answers questions about local text files by reading them with a language model.",
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    ).streamable_http_app(json_response=True)

    async def app(scope, receive, send) -> None:
        """Cancel a request when its caller disconnects (R8).

        The SDK does not: uvicorn only reports the disconnect to whoever calls
        ``receive()`` (pre-verification 1). So the body is taken first, and the
        next message, which can only be the disconnect, cancels the request.
        """
        if scope["type"] != "http":
            await served(scope, receive, send)
            return
        body = []
        while True:
            message = await receive()
            body.append(message)
            if message["type"] != "http.request" or not message.get("more_body"):
                break
        gone = asyncio.ensure_future(receive())

        async def replay():
            if body:
                return body.pop(0)
            return await asyncio.shield(gone)

        request = asyncio.ensure_future(served(scope, replay, send))
        try:
            await asyncio.wait({request, gone}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            request.cancel()
            gone.cancel()
            await asyncio.gather(request, gone, return_exceptions=True)

    return app
