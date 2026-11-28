"""The provider target and request construction.

One OpenAI-compatible endpoint, taken from the settings as it is. There is no
fallback between providers and no branch on a model name or an address: whether
the tool schema is strict and what extra fields go into the body are two
settings.

``request_payload`` is pure so tests can inspect the exact wire request without a
network call.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from openai import AsyncOpenAI

from .config import Settings
from .schemas import tool_schema


@dataclass(frozen=True)
class Route:
    """The provider target of one service."""

    model: str
    base_url: str
    api_key: str
    strict_tools: bool
    extra_body: Mapping[str, Any]


def build_route(settings: Settings) -> Route:
    return Route(
        model=settings.model,
        base_url=settings.base_url,
        api_key=settings.api_key,
        strict_tools=settings.strict_tools,
        extra_body=settings.extra_body,
    )


def build_client(route: Route, *, timeout_ms: int) -> AsyncOpenAI:
    """Build the transport. SDK retries stay off: the pipeline counts attempts."""
    return AsyncOpenAI(
        api_key=route.api_key,
        base_url=route.base_url,
        timeout=timeout_ms / 1000,
        max_retries=0,
    )


def request_payload(
    route: Route,
    messages: list[dict[str, str]],
    schema: type,
    *,
    max_output_tokens: int,
    tool_name: str = "emit_reading",
) -> dict[str, Any]:
    """The exact request body for one structured call (pure, testable).

    The schema is sent with every property required so a model cannot silently
    omit ``facts`` and have a parser fill in an empty list. ``strict`` is only set
    where the settings say the provider takes it (DeepSeek ``/beta``); otherwise
    tool calling is non-strict and relies on local validation.
    """
    function: dict[str, Any] = {
        "name": tool_name,
        "description": "Return the grounded reading result for this input.",
        "parameters": tool_schema(schema, drop_limits=route.strict_tools),
    }
    if route.strict_tools:
        function["strict"] = True
    payload: dict[str, Any] = {
        "model": route.model,
        "messages": messages,
        "temperature": 0.0,
        "max_tokens": max_output_tokens,
        "stream": False,
        "tools": [{"type": "function", "function": function}],
        "tool_choice": {"type": "function", "function": {"name": tool_name}},
    }
    if route.extra_body:
        # The OpenAI SDK puts non-OpenAI fields in extra_body.
        payload["extra_body"] = dict(route.extra_body)
    return payload


__all__ = [
    "Route",
    "build_client",
    "build_route",
    "request_payload",
]
