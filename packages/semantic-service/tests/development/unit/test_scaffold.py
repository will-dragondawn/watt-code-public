"""Tests for the configuration and the model request shape.

Moved from Watt v2's ``test_scaffold.py``. The tests of what the move removed
(the request file, the environment variables, the routing by model name) are
gone with it; the ones about settings and the request body are rewritten for
settings that arrive as values.
"""

from __future__ import annotations

import sys
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import environment  # noqa: E402

environment.enter()

import moved  # noqa: E402
from semantic_service.reading.config import (  # noqa: E402
    MAX_TOTAL_INPUT_BYTES,
    ConfigurationError,
    Settings,
    chunk_bytes_for,
)
from semantic_service.reading.model import build_route, request_payload  # noqa: E402
from semantic_service.reading.schemas import ReadingDraft, tool_schema  # noqa: E402


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "base_url": "https://api.deepseek.com/beta",
        "model": "deepseek-flash",
        "api_key": "test-key",
        "context_window": 1_000_000,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def test_entry_limit_default_is_10_mib() -> None:
    assert MAX_TOTAL_INPUT_BYTES == 10 * 1024 * 1024


def test_configuration_validation() -> None:
    with moved.raises(ConfigurationError, match="too small"):
        _settings(context_window=31_999)
    with moved.raises(ConfigurationError, match="max_output_tokens"):
        _settings(max_output_tokens=0)
    with moved.raises(ConfigurationError, match="max_concurrency"):
        _settings(max_concurrency=0)
    with moved.raises(ConfigurationError, match="model"):
        _settings(model=" ")


def test_chunk_bytes_uses_the_configured_window() -> None:
    one = _settings()
    two = _settings(context_window=2_000_000)
    assert chunk_bytes_for(two) > chunk_bytes_for(one) > 1_000_000
    # A 2M window gives multi-megabyte chunks, not 32K slices.
    assert chunk_bytes_for(two) > 2_000_000


def test_strict_tools_and_extra_body_come_from_the_settings() -> None:
    settings = _settings(
        strict_tools=True, extra_body={"thinking": {"type": "disabled"}}
    )
    route = build_route(settings)
    assert route.base_url == "https://api.deepseek.com/beta"
    assert route.api_key == "test-key"
    assert route.model == "deepseek-flash"
    messages = [{"role": "user", "content": "hello"}]
    payload = request_payload(route, messages, ReadingDraft, max_output_tokens=2048)
    assert payload["messages"] == messages
    assert payload["extra_body"] == {"thinking": {"type": "disabled"}}
    assert payload["tools"][0]["function"]["strict"] is True
    ids = payload["tools"][0]["function"]["parameters"]
    assert "minItems" not in str(ids)
    assert payload["temperature"] == 0.0
    assert payload["max_tokens"] == 2048
    assert payload["model"] == "deepseek-flash"


def test_defaults_send_a_non_strict_schema_and_no_extra_body() -> None:
    settings = _settings(
        base_url="https://openrouter.ai/api/v1", model="x-ai/grok-4.20"
    )
    payload = request_payload(
        build_route(settings), [], ReadingDraft, max_output_tokens=2048
    )
    assert payload["model"] == "x-ai/grok-4.20"
    assert "extra_body" not in payload
    assert "strict" not in payload["tools"][0]["function"]


def test_tool_schema_requires_every_property_and_has_no_defaults() -> None:
    schema = tool_schema(ReadingDraft)
    assert set(schema["required"]) == set(schema["properties"])
    assert "default" not in schema["properties"]["facts"]
    fact = schema["properties"]["facts"]["items"]
    assert set(fact["required"]) == {"id", "text", "support_ids"}
    assert fact["additionalProperties"] is False


def test_gist_id_limits_are_kept_for_openrouter_and_dropped_for_strict_deepseek() -> (
    None
):
    from semantic_service.reading.schemas import GistFinding, GistOutput

    kept = tool_schema(GistOutput)["properties"]["findings"]["items"]["properties"][
        "ids"
    ]
    assert kept["minItems"] == 2 and kept["maxItems"] == 2
    dropped = tool_schema(GistOutput, drop_limits=True)["properties"]["findings"][
        "items"
    ]["properties"]["ids"]
    assert "minItems" not in dropped and "maxItems" not in dropped
    assert GistFinding(ids=[7], note="one line").ids == [7, 7]


def test_contiguous_skim_id_run_collapses_to_endpoints_but_gaps_are_rejected() -> None:
    from pydantic import ValidationError
    from semantic_service.reading.schemas import GistFinding

    assert GistFinding(ids=[4, 5, 6], note="range").ids == [4, 6]
    assert GistFinding(ids=[9], note="one line").ids == [9, 9]
    with moved.raises(ValidationError):
        GistFinding(ids=[4, 6, 9], note="not a contiguous range")


def test_empty_reading_draft_is_rejected_but_explicit_unanswered_is_valid() -> None:
    from pydantic import ValidationError

    with moved.raises(ValidationError):
        ReadingDraft.model_validate({})
    assert ReadingDraft(status="unanswered").status == "unanswered"


MovedTests = moved.suite(globals())
