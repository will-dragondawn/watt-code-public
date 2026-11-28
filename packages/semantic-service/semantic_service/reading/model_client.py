"""Structured-call adapter over the provider's OpenAI-compatible API.

The pipeline owns retries and concurrency; this layer sends one request, maps the
reply into the experiment's small error vocabulary, and records usage for *every*
response before any parsing or citation validation. A reply that parses badly has
already been billed, so its usage must survive the failure (decision 0016).

Nothing the model returned is written anywhere by this layer.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx2
from pydantic import BaseModel, ValidationError

from .concurrency import ModelCallError, ModelRateLimited
from .model import Route, request_payload
from .types import SchemaError, Usage


class StructuredModel:
    """Callable ``(schema, messages, validation_context) -> (model, Usage)``.

    ``attempt_usage`` holds one entry per physical response in send order; ``None``
    means the provider may have billed the attempt but no usable usage was
    received (timeout, transport failure, or a usage object with no readable
    token fields). Callers must not treat it as zero. A present usage object with
    no reasoning-token detail yields ``reasoning_reported=False`` rather than a
    fabricated reported zero.
    """

    def __init__(
        self,
        client: Any,
        route: Route,
        *,
        timeout_ms: int,
        max_output_tokens: int,
    ) -> None:
        self._client = client
        self._route = route
        self._timeout_s = timeout_ms / 1000
        self._max_output_tokens = max_output_tokens
        self.attempt_usage: list[Usage | None] = []
        # Not in v2: responses received, whether or not they reported usage.
        self.responses = 0
        self.provider_model: str | None = None

    async def __call__(
        self,
        schema: type[BaseModel],
        messages: list[dict[str, str]],
        validation_context: dict[str, Any] | None = None,
    ) -> tuple[BaseModel, Usage]:
        payload = request_payload(
            self._route,
            messages,
            schema,
            max_output_tokens=self._max_output_tokens,
        )
        try:
            response = await asyncio.wait_for(
                self._client.chat.completions.create(**payload),
                timeout=self._timeout_s,
            )
        except asyncio.TimeoutError as exc:
            self.attempt_usage.append(None)
            raise ModelCallError("model call timed out", retryable=True) from exc
        except asyncio.CancelledError:
            # Not in v2: a request cancelled in flight was still sent, and may
            # be billed, so it counts as an attempt with unknown usage.
            self.attempt_usage.append(None)
            raise
        except Exception as exc:
            self.attempt_usage.append(None)
            raise _map_provider_error(exc) from exc

        usage = _usage(response)
        self.attempt_usage.append(usage)
        self.responses += 1
        self.provider_model = getattr(response, "model", None) or self.provider_model

        choice = response.choices[0] if getattr(response, "choices", None) else None
        finish_reason = getattr(choice, "finish_reason", None)
        calls = getattr(getattr(choice, "message", None), "tool_calls", None) or ()
        arguments = (
            getattr(getattr(calls[0], "function", None), "arguments", None)
            if len(calls) == 1
            else None
        )
        if choice is None:
            raise SchemaError("the reply contained no completion")
        if finish_reason == "length":
            # Truncation is a repairable output-shape failure, not a transport
            # failure: on a very large chunk the model can spend the whole output
            # cap on findings. Ask again for a shorter result instead of silently
            # abandoning the chunk (which previously lost whole excerpts).
            raise SchemaError(
                "the reply was truncated by the output cap; return a shorter "
                "result with fewer findings and brief notes"
            )
        if len(calls) != 1:
            raise SchemaError(f"expected exactly one tool call, received {len(calls)}")
        try:
            return (
                schema.model_validate_json(arguments, context=validation_context),
                usage or Usage(),
            )
        except ValidationError as exc:
            feedback = "; ".join(
                f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
                for item in exc.errors(include_input=False, include_url=False)[:5]
            )
            raise SchemaError(
                "the reply did not match the schema: " + feedback
            ) from exc
        except ValueError as exc:
            raise SchemaError("tool arguments were not valid JSON") from exc


def _usage(response: Any) -> Usage | None:
    raw = getattr(response, "usage", None)
    if raw is None:
        return None
    details = _field(raw, "completion_tokens_details") or {}
    prompt_details = _field(raw, "prompt_tokens_details") or {}
    reasoning = _optional_nested(details, "reasoning_tokens")
    cache_read = _optional_nested(prompt_details, "cached_tokens")
    if cache_read is None:
        cache_read = _optional_value(raw, "prompt_cache_hit_tokens")
    input_tokens = _optional_value(raw, "prompt_tokens")
    if input_tokens is None:
        input_tokens = _optional_value(raw, "input_tokens")
    output_tokens = _optional_value(raw, "completion_tokens")
    if output_tokens is None:
        output_tokens = _optional_value(raw, "output_tokens")
    if (
        input_tokens is None
        and output_tokens is None
        and reasoning is None
        and cache_read is None
    ):
        # A usage object with no readable token fields is not a reported zero;
        # treating it as zero would hide a billed-but-unaccounted attempt.
        return None
    return Usage(
        input_tokens=input_tokens or 0,
        output_tokens=output_tokens or 0,
        reasoning_tokens=reasoning or 0,
        cache_read_tokens=cache_read or 0,
        reasoning_reported=reasoning is not None,
    )


def _optional_value(raw: Any, name: str) -> int | None:
    value = getattr(raw, name, None)
    if value is None:
        extra = getattr(raw, "model_extra", None) or {}
        value = extra.get(name)
    try:
        return int(value) if value is not None else None
    except TypeError, ValueError:
        return None


def _field(raw: Any, name: str) -> dict[str, Any]:
    value = getattr(raw, name, None)
    if value is None:
        extra = getattr(raw, "model_extra", None) or {}
        value = extra.get(name)
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump()
    if isinstance(value, dict):
        return value
    # Plain-object test doubles and SDK versions without model_dump.
    return vars(value) if hasattr(value, "__dict__") else {}


def _optional_nested(values: dict[str, Any], name: str) -> int | None:
    value = values.get(name)
    try:
        return int(value) if value is not None else None
    except TypeError, ValueError:
        return None


def _map_provider_error(exc: BaseException) -> Exception:
    current: BaseException | None = exc
    for _ in range(10):
        if current is None:
            break
        status = getattr(current, "status_code", None)
        headers = getattr(getattr(current, "response", None), "headers", None)
        if status == 429:
            retry_after = _retry_after(headers)
            return ModelRateLimited(
                "provider rate limit (429)", retry_after=retry_after
            )
        if isinstance(status, int) and (status in (408, 409) or status >= 500):
            return ModelCallError(
                f"transient provider error (HTTP {status})", retryable=True
            )
        if isinstance(current, httpx2.TransportError):
            return ModelCallError(
                f"transport error: {type(current).__name__}", retryable=True
            )
        current = current.__cause__
    return ModelCallError(f"{type(exc).__name__}: {str(exc)[:200]}", retryable=False)


def _retry_after(headers: Any) -> float | None:
    if headers is None:
        return None
    raw = headers.get("retry-after")
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return None


__all__ = ["SchemaError", "StructuredModel", "Usage"]
