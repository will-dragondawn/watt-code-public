"""Typed configuration of the reading pipeline.

Every value comes from the caller (``semantic_service.settings`` reads the
service's config file); nothing here reads the environment, and nothing branches
on a model name or an address: what differs between providers is data.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

DEFAULT_MAX_OUTPUT_TOKENS = 2_048
DEFAULT_TIMEOUT_MS = 180_000
DEFAULT_MAX_CONCURRENCY = 8

MAX_TOTAL_INPUT_BYTES = 10 * 1024 * 1024
"""Application entry cap: the sum of all document bytes must not exceed 10 MiB."""

# Conservative mixed-text estimate; the provider exposes no trustworthy local
# token count. Same ratio the old reading agent uses.
TOKENS_PER_BYTE = 0.6
# Framing + question + schema text sent with every chunk.
FIXED_PROMPT_OVERHEAD_TOKENS = 1_024
# Fraction of the estimated input capacity a chunk may occupy, leaving room for
# the estimate's error and the rendered per-line id prefixes.
CHUNK_HEADROOM = 0.8


class ConfigurationError(ValueError):
    """The configuration is unusable."""


@dataclass(frozen=True)
class Settings:
    """Validated configuration of one reading service."""

    base_url: str
    model: str
    """Sent to the provider as it is."""

    api_key: str
    context_window: int
    strict_tools: bool = False
    """Send tool schemas with ``strict`` and without the length limits."""

    extra_body: Mapping[str, Any] = field(default_factory=dict)
    """Merged into every request body as it is."""

    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    timeout_ms: int = DEFAULT_TIMEOUT_MS
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY

    def __post_init__(self) -> None:
        if not self.model.strip():
            raise ConfigurationError("model must not be empty")
        if self.context_window < 32_000:
            raise ConfigurationError(
                f"context_window={self.context_window} is too small for chunking"
            )
        if self.max_output_tokens <= 0:
            raise ConfigurationError("max_output_tokens must be positive")
        if self.context_window <= self.max_output_tokens + FIXED_PROMPT_OVERHEAD_TOKENS:
            raise ConfigurationError(
                "context_window must exceed max_output_tokens + fixed prompt overhead"
            )
        if self.timeout_ms <= 0:
            raise ConfigurationError("timeout_ms must be positive")
        if self.max_concurrency < 1:
            raise ConfigurationError("max_concurrency must be at least 1")


def chunk_bytes_for(settings: Settings, *, lines_per_byte: float = 0.0) -> int:
    """Largest source-byte chunk whose rendered prompt fits the model window.

    ``lines_per_byte`` lets callers account for the rendered per-line id prefix
    (``<id>: ``); the default is a plain byte estimate used by ``inspect``.
    """
    headroom_tokens = (
        settings.context_window
        - settings.max_output_tokens
        - FIXED_PROMPT_OVERHEAD_TOKENS
    )
    usable_tokens = max(0.0, headroom_tokens) * CHUNK_HEADROOM
    source_bytes = usable_tokens / TOKENS_PER_BYTE
    if lines_per_byte > 0:
        source_bytes = source_bytes / (1.0 + lines_per_byte)
    return max(1_024, int(source_bytes))


__all__ = [
    "ConfigurationError",
    "MAX_TOTAL_INPUT_BYTES",
    "Settings",
    "TOKENS_PER_BYTE",
    "chunk_bytes_for",
]
