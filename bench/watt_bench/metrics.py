"""Attempt metrics from DSH session logs (R16); nothing else is stored.

Only calls whose step started before ended_at count. The context of one call
is inputTokens + cacheReadTokens + cacheWriteTokens (DSH's four usage fields
do not overlap; with totalTokens present, context + output must equal it).
Subagent sessions and compaction summaries add to the totals, never to the
main curve.
"""

from __future__ import annotations

import json
from pathlib import Path

from watt_bench import semantic


def rows(log: bytes) -> list[dict]:
    """The log's events, one per newline: a tool result may hold raw characters (from a binary file)
    that str.splitlines() would also break on. A log read while DSH is writing it can end in half a
    line; that one is left out."""
    lines = [
        line
        for line in log.decode("utf-8", "replace").split("\n")
        if line.strip().startswith("{")
    ]
    found = []
    for index, line in enumerate(lines):
        try:
            found.append(json.loads(line))
        except ValueError:
            if index != len(lines) - 1:
                raise
    return found


def _calls(log_rows: list[dict], ended_at: int) -> list[tuple[int, dict]]:
    """(end time, usage) of every model reply whose step started before ended_at."""
    started: dict[tuple, int] = {}
    calls = []
    for row in log_rows:
        data = row.get("data") or {}
        key = (data.get("turn"), data.get("step"))
        if row.get("type") == "step/start":
            started[key] = row["time"]
        elif row.get("type") == "assistant/message" and "usage" in data:
            if started.get(key, row["time"]) < ended_at:
                calls.append((row["time"], data["usage"]))
    return calls


def _context(usage: dict) -> int:
    return (
        usage.get("inputTokens", 0)
        + usage.get("cacheReadTokens", 0)
        + usage.get("cacheWriteTokens", 0)
    )


def _consistent(usage: dict) -> bool:
    return (
        "totalTokens" not in usage
        or _context(usage) + usage.get("outputTokens", 0) == usage["totalTokens"]
    )


def attempt_metrics(
    main: list[dict],
    children: list[list[dict]],
    prompt_at: int,
    ended_at: int,
    semantic_usage: Path | None = None,
) -> dict:
    main_calls = _calls(main, ended_at)
    extra = [usage for child in children for _, usage in _calls(child, ended_at)]
    extra += [
        row["data"]["usage"]
        for row in main
        if row.get("type") == "compaction/summary"
        and "usage" in (row.get("data") or {})
        and row["time"] < ended_at
    ]
    all_usage = [usage for _, usage in main_calls] + extra
    contexts = [_context(usage) for _, usage in main_calls]
    read = sum(usage.get("cacheReadTokens", 0) for _, usage in main_calls)
    return {
        "curve": [
            {"t": end - prompt_at, "context": _context(usage)}
            for end, usage in main_calls
        ],
        "context_peak": max(contexts, default=0),
        "cache_hit": read / sum(contexts) if sum(contexts) else 0.0,
        "output_tokens": sum(usage.get("outputTokens", 0) for usage in all_usage),
        "tokens_total": sum(
            _context(usage) + usage.get("outputTokens", 0) for usage in all_usage
        ),
        "calls_main": len(main_calls),
        "calls_total": len(all_usage),
        "wall_ms": (main_calls[-1][0] - prompt_at) if main_calls else 0,
        "usage_consistent": all(_consistent(usage) for usage in all_usage),
        # What the run's semantic service spent for this attempt; it is in no session log (R17).
        "semantic": semantic.usage_between(semantic_usage, prompt_at, ended_at)
        if semantic_usage
        else None,
    }
