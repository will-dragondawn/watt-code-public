"""Offline tests for the structured-call adapter (no network, no key)."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import environment  # noqa: E402

environment.enter()

import moved  # noqa: E402
from semantic_service.reading.model import Route  # noqa: E402
from semantic_service.reading.model_client import StructuredModel  # noqa: E402
from semantic_service.reading.schemas import ReadingDraft  # noqa: E402
from semantic_service.reading.types import SchemaError, Usage  # noqa: E402

ROUTE = Route(
    model="deepseek-flash",
    base_url="https://example.invalid",
    api_key="test",
    strict_tools=True,
    extra_body={},
)


class _FakeCompletions:
    def __init__(self, response: Any) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return self.response


def _model(response: Any) -> tuple[StructuredModel, _FakeCompletions]:
    completions = _FakeCompletions(response)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return (
        StructuredModel(client, ROUTE, timeout_ms=1_000, max_output_tokens=128),
        completions,
    )


def _response(arguments: str, *, finish_reason: str = "tool_calls") -> Any:
    usage = SimpleNamespace(
        prompt_tokens=120,
        completion_tokens=30,
        prompt_tokens_details=SimpleNamespace(cached_tokens=80),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=0),
        model_dump=lambda **_: {
            "prompt_tokens": 120,
            "completion_tokens": 30,
        },
    )
    return SimpleNamespace(
        id="resp-1",
        model="deepseek-flash",
        usage=usage,
        choices=[
            SimpleNamespace(
                finish_reason=finish_reason,
                message=SimpleNamespace(
                    tool_calls=[
                        SimpleNamespace(
                            function=SimpleNamespace(
                                name="emit_reading", arguments=arguments
                            )
                        )
                    ]
                ),
            )
        ],
    )


async def test_usage_survives_a_schema_failure() -> None:
    model, _ = _model(_response('{"facts": [{"id": "f1"}]}'))
    with moved.raises(SchemaError):
        await model(ReadingDraft, [])
    assert model.attempt_usage == [
        Usage(
            input_tokens=120,
            output_tokens=30,
            cache_read_tokens=80,
            reasoning_reported=True,
        )
    ]
    assert model.provider_model == "deepseek-flash"


async def test_finish_reason_length_is_a_repairable_schema_error() -> None:
    model, _ = _model(_response("{}", finish_reason="length"))
    with moved.raises(SchemaError) as caught:
        await model(ReadingDraft, [])
    assert "truncated" in str(caught.value)
    assert "shorter" in str(caught.value)
    assert model.attempt_usage == [
        Usage(
            input_tokens=120,
            output_tokens=30,
            cache_read_tokens=80,
            reasoning_reported=True,
        )
    ]


async def test_timeout_is_recorded_as_unknown_usage() -> None:
    class _Slow:
        async def create(self, **kwargs: Any) -> Any:
            import asyncio

            await asyncio.sleep(10)

    client = SimpleNamespace(chat=SimpleNamespace(completions=_Slow()))
    model = StructuredModel(client, ROUTE, timeout_ms=5, max_output_tokens=128)
    with moved.raises(Exception):
        await model(ReadingDraft, [])
    assert model.attempt_usage == [None]


async def test_usage_without_reasoning_detail_is_not_a_reported_zero() -> None:
    response = _response("{}")
    response.usage.completion_tokens_details = SimpleNamespace()
    model, _ = _model(response)
    with moved.raises(SchemaError):
        await model(ReadingDraft, [])
    usage = model.attempt_usage[0]
    assert usage is not None
    assert usage.reasoning_tokens == 0
    assert usage.reasoning_reported is False


async def test_usage_with_no_readable_token_fields_is_unknown() -> None:
    response = _response("{}")
    response.usage = SimpleNamespace()
    model, _ = _model(response)
    with moved.raises(SchemaError):
        await model(ReadingDraft, [])
    assert model.attempt_usage == [None]


MovedTests = moved.suite(globals())
