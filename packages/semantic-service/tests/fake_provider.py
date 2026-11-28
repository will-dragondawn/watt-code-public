#!/usr/bin/env python3
"""A scripted model provider for the offline tests: one local HTTP server.

It answers ``POST /chat/completions`` the way an OpenAI-compatible API does,
with the tool call that ``fake_model.FakeStructured`` derives from the prompt,
so the service's real client, retries and parsing run against it. Once
listening it prints its base URL on one stdout line.

    python fake_provider.py SCRIPT.json

SCRIPT.json::

    {"answers": {"<question>": "<answer>"},      # as FakeStructured takes them
     "needles": {"<question>": "<text a relevant line contains>"},
     "cite_all": false,                            # cite every relevant line, not the first
     "delay": 0.0,                                 # seconds before every response
     "watch": ["<text>"],                          # texts to look for in every request
     "usage": true,                                # false: responses report no usage
     "rules": [{"kind": "skim" | "leaf" | "merge" | "any",
                "contains": "<text in the prompt>", "lacks": "<text not in it>",
                "status": 429, "body": "<response body>"}]}

The first rule a request matches decides its failure; ``contains`` and ``lacks``
are optional. ``GET /log`` returns one entry per request received: its kind, its
Authorization header, the prompt tokens it reports, which of the watched texts
it contained, when it arrived, and when it was answered or its caller
disconnected first.
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn  # noqa: E402
from fake_model import FakeStructured  # noqa: E402
from semantic_service.reading.schemas import GistOutput, ReadingDraft  # noqa: E402

MODEL = "fake-model-1"


def build(script: dict):
    fake = FakeStructured(
        answers=script.get("answers"),
        needles=script.get("needles"),
        cite_all=bool(script.get("cite_all")),
    )
    delay = float(script.get("delay", 0.0))
    rules = script.get("rules", [])
    log: list[dict] = []

    async def respond(send, status: int, body: bytes, headers=()) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [(b"content-type", b"application/json"), *headers],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def app(scope, receive, send) -> None:
        if scope["type"] != "http":
            return
        if scope["method"] == "GET":
            await respond(send, 200, json.dumps(log).encode())
            return
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        request = json.loads(body)
        prompt = request["messages"][-1]["content"]
        for message in request["messages"]:
            if "Child reading results:" in message["content"]:
                kind = "merge"
                break
            if "Text part:" in message["content"]:
                kind = "skim"
                break
        else:
            kind = "leaf"
        entry = {
            "kind": kind,
            "authorization": dict(scope["headers"]).get(b"authorization", b"").decode(),
            "prompt_tokens": len(prompt) // 4,
            "seen": [text for text in script.get("watch", []) if text.encode() in body],
            "arrived": time.time(),
            "answered": None,
            "disconnected": None,
        }
        log.append(entry)
        if delay:
            gone = asyncio.ensure_future(receive())
            await asyncio.wait({gone}, timeout=delay)
            if gone.done():
                entry["disconnected"] = time.time()
                return
            gone.cancel()
        text = "\n".join(message["content"] for message in request["messages"])
        for rule in rules:
            if (
                rule.get("kind", "any") in ("any", kind)
                and rule.get("contains", "") in text
                and ("lacks" not in rule or rule["lacks"] not in text)
            ):
                entry["answered"] = time.time()
                await respond(
                    send,
                    rule["status"],
                    rule.get("body", "{}").encode(),
                    [(b"retry-after", b"0")],
                )
                return
        schema = GistOutput if kind == "skim" else ReadingDraft
        value, _ = await fake(schema, request["messages"], None)
        reply = {
            "id": "fake-1",
            "object": "chat.completion",
            "created": 0,
            "model": MODEL,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call-1",
                                "type": "function",
                                "function": {
                                    "name": "emit_reading",
                                    "arguments": value.model_dump_json(),
                                },
                            }
                        ],
                    },
                }
            ],
            "usage": {
                "prompt_tokens": len(prompt) // 4,
                "completion_tokens": 20,
                "total_tokens": len(prompt) // 4 + 20,
                "prompt_cache_hit_tokens": 7,
            },
        }
        if not script.get("usage", True):
            del reply["usage"]
        entry["answered"] = time.time()
        await respond(send, 200, json.dumps(reply).encode())

    return app


def main() -> None:
    script = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    print(f"http://127.0.0.1:{listener.getsockname()[1]}", flush=True)
    uvicorn.Server(uvicorn.Config(build(script), log_level="warning")).run(
        sockets=[listener]
    )


if __name__ == "__main__":
    main()
