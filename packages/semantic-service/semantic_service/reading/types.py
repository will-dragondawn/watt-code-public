"""Shared result/error types for the ported reading-v2 pipeline."""

from __future__ import annotations

from dataclasses import dataclass

from .concurrency import ModelCallError


class SchemaError(ModelCallError):
    """A reply parsed but did not match the schema; one repair is allowed."""

    def __init__(self, feedback: str) -> None:
        super().__init__("schema:" + feedback[:512], retryable=False)


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cache_read_tokens: int = 0
    reasoning_reported: bool = False

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            reasoning_tokens=self.reasoning_tokens + other.reasoning_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            reasoning_reported=self.reasoning_reported or other.reasoning_reported,
        )
