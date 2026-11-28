#!/usr/bin/env python3
"""A small MCP service over Streamable HTTP for the service-use tests.

Five functions: ``ask`` and ``summarize`` take nested types and return the same
output type (``Answer``), ``raw`` has no output schema, ``fail`` always returns
an error, ``needs_input`` answers ``input_required``. Once listening it prints
its URL on one stdout line. It runs on the test environment
(tests/support/requirements.lock), not on the runtime's.

    --json | --sse  every response is one JSON object (the default), or an
                    event stream that carries a notification first
    --page-size N   the function list comes N entries a page
    --log PATH      append one line per request to PATH: its Mcp-Method header
    --log-requests PATH
                    append one JSON line per request to PATH: its headers and
                    the SHA-256 of its body (service-relay)
    --gzip          every response body is gzip-compressed (JSON responses only)
    --header-bytes N
                    every response carries an extra header of N bytes
    --require-auth VALUE
                    answer 401 with a JSON-RPC error "unauthorized" unless the
                    Authorization header is exactly VALUE (service-relay)

    --contract 2    ask's request gains a required field, so a request built
                    from contract 1 is refused by the service
    --bad-result    ask's result lacks a required field
    --delay S       every call sleeps S seconds first
    --secret TEXT   TEXT is put into every returned value
    --variant keyword | conflict
                    a different service whose function name is a Python keyword,
                    or whose two functions define one type name differently
    --instructions-file PATH
                    every function list carries the JSON value in PATH, read at
                    that moment, as its instructions (service-instructions);
                    no key while the file does not exist
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import hashlib
import json
import os
import socket
from typing import Literal

import mcp_types as types
import uvicorn
from mcp.server.lowlevel import Server
from pydantic import BaseModel, Field, ValidationError

INSTRUCTIONS_KEY = "com.dragon-dawn-workshop/instructions"


class Scope(BaseModel):
    paths: list[str] = Field(description="Files or directories to read.")
    depth: int | None = Field(default=None, description="How many levels to follow.")


class Citation(BaseModel):
    path: str
    line: int = Field(ge=1)


class Answer(BaseModel):
    text: str = Field(description="The answer.")
    citations: list[Citation]


class AskArguments(BaseModel):
    question: str = Field(description="What to find out.")
    scope: Scope | None = Field(default=None, description="Where to look.")


class AskArgumentsV2(AskArguments):
    language: str = Field(description="Language of the answer.")


class SummarizeArguments(BaseModel):
    path: str = Field(description="The file to summarize.")
    style: Literal["short", "long"] = "short"


class RawArguments(BaseModel):
    text: str


class FailArguments(BaseModel):
    reason: str


def _text(text: str, *, is_error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)], is_error=is_error
    )


def build(args: argparse.Namespace) -> Server:
    secret = args.secret
    ask_arguments = AskArgumentsV2 if args.contract == 2 else AskArguments

    def answer(text: str) -> types.CallToolResult:
        value = Answer(
            text=text + secret, citations=[Citation(path="src/app.py", line=12)]
        ).model_dump(mode="json")
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=value["text"])],
            structured_content=value,
        )

    def ask(arguments: AskArguments) -> types.CallToolResult:
        result = answer(f"answer to {arguments.question}")
        if args.bad_result:
            del result.structured_content["citations"]
        return result

    def summarize(arguments: SummarizeArguments) -> types.CallToolResult:
        return answer(f"{arguments.style} summary of {arguments.path}")

    def raw(arguments: RawArguments) -> types.CallToolResult:
        return _text(f"raw: {arguments.text}{secret}")

    def fail(arguments: FailArguments) -> types.CallToolResult:
        return _text(f"failed on purpose: {arguments.reason}", is_error=True)

    answer_schema = Answer.model_json_schema()
    functions = {
        "ask": ("Answer a question about the code.\nReads the files in scope first.", ask_arguments, answer_schema, ask),
        "summarize": ("Summarize one file.", SummarizeArguments, answer_schema, summarize),
        "raw": ("Echo the text back.", RawArguments, None, raw),
        "fail": ("Always fails.", FailArguments, None, fail),
        "needs_input": ("Asks the client for more input.", RawArguments, None, raw),
    }  # fmt: skip
    if args.variant == "keyword":
        functions = {"class": ("Named like a keyword.", RawArguments, None, raw)}
    if args.variant == "conflict":
        other = {
            "type": "object",
            "title": "Answer",
            "properties": {"value": {"type": "integer"}},
            "required": ["value"],
        }
        functions = {
            "first": ("One Answer.", RawArguments, answer_schema, raw),
            "second": ("Another Answer.", RawArguments, other, raw),
        }

    async def streamed(context) -> None:
        # The SDK answers with an event stream once the handler has emitted.
        if args.sse:
            await context.session.send_progress_notification(
                "mock", 0.5, related_request_id=str(context.request_id)
            )

    async def list_tools(context, params) -> types.ListToolsResult:
        await streamed(context)
        tools = [
            types.Tool(
                name=name,
                description=description,
                input_schema=arguments.model_json_schema(),
                output_schema=output,
            )
            for name, (description, arguments, output, _) in functions.items()
        ]
        start = int(params.cursor) if params and params.cursor else 0
        end = start + (args.page_size or len(tools))
        meta = None
        if args.instructions_file and os.path.exists(args.instructions_file):
            with open(args.instructions_file, encoding="utf-8") as handle:
                meta = {INSTRUCTIONS_KEY: json.load(handle)}
        return types.ListToolsResult(
            tools=tools[start:end],
            next_cursor=str(end) if end < len(tools) else None,
            ttl_ms=0,
            cache_scope="private",
            _meta=meta,
        )

    async def call_tool(
        context, params
    ) -> types.CallToolResult | types.InputRequiredResult:
        await streamed(context)
        await asyncio.sleep(args.delay)
        if params.name == "needs_input":
            return types.InputRequiredResult(request_state="mock")
        _, arguments, _, handler = functions[params.name]
        try:
            parsed = arguments.model_validate(params.arguments or {})
        except ValidationError as error:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
                for item in error.errors(include_input=False)
            )
            return _text(f"invalid arguments: {problems}", is_error=True)
        return handler(parsed)

    return Server(
        "mock-service",
        title="Mock Service",
        version="0.3.1",
        description="A mock service for tests.\nIt answers questions about code.",
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )


def _replaying(messages: list, receive):
    """A receive that first gives back the messages already read."""
    pending = list(messages)

    async def replay():
        return pending.pop(0) if pending else await receive()

    return replay


def _reshaping(send, compress: bool, header_bytes: int):
    """A send that adds a large header and/or gzips the whole body (sent once, at the end)."""
    start: dict = {}
    body = b""

    async def reshaped(message):
        nonlocal body
        if message["type"] == "http.response.start":
            headers = [item for item in message.get("headers", []) if item[0].lower() != b"content-length"]  # fmt: skip
            if header_bytes:
                headers.append((b"x-big", b"h" * header_bytes))
            if compress:
                headers.append((b"content-encoding", b"gzip"))
            start.update({**message, "headers": headers})
            if not compress:
                await send(start)
            return
        if not compress:
            await send(message)
            return
        body += message.get("body", b"")
        if not message.get("more_body"):
            await send(start)
            await send({"type": "http.response.body", "body": gzip.compress(body)})

    return reshaped


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--contract", type=int, choices=(1, 2), default=1)
    parser.add_argument("--bad-result", action="store_true")
    parser.add_argument("--delay", type=float, default=0.0)
    parser.add_argument("--secret", default="")
    parser.add_argument("--variant", choices=("keyword", "conflict"))
    parser.add_argument("--instructions-file")
    form = parser.add_mutually_exclusive_group()
    form.add_argument("--json", action="store_true")
    form.add_argument("--sse", action="store_true")
    parser.add_argument("--page-size", type=int, default=0)
    parser.add_argument("--log")
    parser.add_argument("--log-requests")
    parser.add_argument("--require-auth")
    parser.add_argument("--gzip", action="store_true")
    parser.add_argument("--header-bytes", type=int, default=0)
    args = parser.parse_args()

    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", args.port))
    print(f"http://127.0.0.1:{listener.getsockname()[1]}/mcp", flush=True)
    # The SDK's own 4 MiB request limit would hide service-relay's 16 MB check.
    served = build(args).streamable_http_app(
        json_response=not args.sse, max_request_body_size=64 * 1024 * 1024
    )

    async def app(scope, receive, send):
        if args.log and scope["type"] == "http":
            method = dict(scope["headers"]).get(b"mcp-method", b"-").decode()
            with open(args.log, "a", encoding="utf-8") as handle:
                handle.write(f"{scope['method']} {method}\n")
        if scope["type"] == "http" and (args.log_requests or args.require_auth):
            # Read the whole body once, then hand the same messages on unchanged.
            messages, body = [], b""
            while True:
                message = await receive()
                messages.append(message)
                body += message.get("body", b"")
                if not message.get("more_body"):
                    break
            headers = {
                name.decode(): value.decode() for name, value in scope["headers"]
            }
            if args.log_requests:
                line = {"headers": headers, "sha256": hashlib.sha256(body).hexdigest(), "size": len(body)}  # fmt: skip
                with open(args.log_requests, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps(line) + "\n")
            if args.require_auth and headers.get("authorization") != args.require_auth:
                try:
                    request_id = json.loads(body).get("id")
                except ValueError:
                    request_id = None
                reply = json.dumps({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32001, "message": "unauthorized"}}).encode()  # fmt: skip
                await send({"type": "http.response.start", "status": 401, "headers": [(b"content-type", b"application/json")]})  # fmt: skip
                await send({"type": "http.response.body", "body": reply})
                return
            receive = _replaying(messages, receive)
        if scope["type"] == "http" and (args.gzip or args.header_bytes):
            send = _reshaping(send, args.gzip, args.header_bytes)
        await served(scope, receive, send)

    uvicorn.Server(uvicorn.Config(app, log_level="warning")).run(sockets=[listener])


if __name__ == "__main__":
    main()
