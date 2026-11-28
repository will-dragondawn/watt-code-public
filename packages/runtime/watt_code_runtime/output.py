"""The single model-output exit: `show_to_llm` and its per-message budget.

Ported from old Watt `services/execution-worker/.../context_entry.py` (bind_log +
bound_log_message) and `watt_contracts/logging.py` (level labels), renamed only.
Handle/Stub special cases, cumulative budgets and second truncation points are
deliberately absent (owner-approved F1 scope).
"""

from __future__ import annotations

from typing import Callable

LOG_LEVELS: tuple[str, ...] = ("debug", "info", "warn", "error")
# The per-message system limit is a host setting; an execute frame carries one of these.
SHOW_LIMIT_CHOICES: tuple[int, ...] = (2048, 8192, 32768, 131072, 262144, 524288)
LEVEL_PREFIXES: dict[str, str] = {
    "debug": "⚪ [DEBUG] ",
    "info": "🔵 [INFO] ",
    "warn": "🟠 [WARN] ",
    "error": "🔴 [ERROR] ",
}
# The note names who cut the message and how much of the body is shown.
TRUNCATION_TEMPLATE = "\n[truncated by show_to_llm: {shown} of {total} bytes]"


class ModelVisibleError(Exception):
    """A deliberately visible error: its message is the model-facing text.

    Only public argument errors of the model-facing API inherit this type; the
    runtime does not whitelist whole TypeError/OSError families through it.
    """


def render_log_value(value: object) -> str:
    """Render a value without expanding anything symbolic: strings verbatim, else repr."""
    if isinstance(value, str):
        return value
    try:
        return repr(value)
    except Exception:  # noqa: BLE001 - a broken repr must not break the cell
        return object.__repr__(value)


def bound_log_message(value: object, size: int, budget: int) -> str:
    """Render one message body and cut it to the model's size.

    size bounds the body alone; the truncation note follows it and is not
    counted. budget bounds body and note together (the system limit less the
    level prefix), so a size near or above it shows less than size.
    """
    rendered = render_log_value(value)
    encoded = rendered.encode("utf-8")
    total = len(encoded)
    if total <= min(size, budget):
        return rendered

    kept = min(total, size, budget)
    while kept > 0:
        prefix = encoded[:kept].decode("utf-8", "ignore")
        kept_bytes = len(prefix.encode("utf-8"))
        note = TRUNCATION_TEMPLATE.format(shown=kept_bytes, total=total)
        if kept_bytes + len(note.encode("utf-8")) <= budget:
            return prefix + note
        kept -= 1

    note = TRUNCATION_TEMPLATE.format(shown=0, total=total)
    return note if len(note.encode("utf-8")) <= budget else ""


def bind_show_to_llm(
    deliver: Callable[[str], None], budget: Callable[[], int]
) -> Callable[..., None]:
    """Build show_to_llm(value, *, size, level) passing each rendered line to deliver.

    budget() is the current execution's per-message limit (showMaxBytes); it is
    read per call, so the function is bound once and aliases keep working.
    """

    def show_to_llm(value: object, *, size: object = ..., level: str = "info") -> None:
        if size is ...:
            raise ModelVisibleError(
                "show_to_llm(value, size=...) requires a size: the UTF-8 byte ceiling for this message"
            )
        if isinstance(size, bool) or not isinstance(size, int):
            raise ModelVisibleError(
                "show_to_llm(size=...) must be a positive integer number of UTF-8 bytes"
            )
        if size <= 0:
            raise ModelVisibleError(
                "show_to_llm(size=...) must be greater than zero bytes"
            )
        if level not in LOG_LEVELS:
            raise ModelVisibleError(
                "show_to_llm(level=...) must be one of: " + ", ".join(LOG_LEVELS)
            )
        # Each level pays for its own prefix: DEBUG and ERROR are a byte longer than INFO.
        prefix = LEVEL_PREFIXES[level]
        body_budget = max(0, budget() - len(prefix.encode("utf-8")))
        deliver(prefix + bound_log_message(value, size, body_budget))

    return show_to_llm
