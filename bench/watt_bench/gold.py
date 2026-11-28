"""Problems whose own reference fix does not pass on the judge host (R15).

Nothing is checked ahead of time. When nobody in a run solved a problem, the
worker judges its gold patch once with the same image; the answer is kept
here with the swe-bench-tasks commit it was checked against. A problem whose
gold patch fails is unjudgeable: it leaves the denominator of every run on
that commit and is skipped when sampling new problem sets. Kept at
$WATT_BENCH_HOME/gold.json; only the verdict is stored, never the patch.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from watt_bench import machine

PATH = machine.HOME / "gold.json"


def load(path: Path | None = None) -> dict:
    """{instance: {tasks_commit: {"resolved": bool, "checked_at": ms}}}: a verdict holds for one commit."""
    path = path or PATH
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def known(records: dict, instance: str, tasks_commit: str) -> bool:
    return tasks_commit in records.get(instance, {})


def unjudgeable(records: dict, tasks_commit: str | None) -> set[str]:
    """Problems whose gold patch failed on this commit."""
    return {
        instance
        for instance, by_commit in records.items()
        if not by_commit.get(tasks_commit, {"resolved": True})["resolved"]
    }


def skip_list(records: dict) -> list[str]:
    """Every failed gold verdict as instance@commit, for the sampler (it knows its own commit)."""
    return sorted(
        f"{instance}@{commit}"
        for instance, by_commit in records.items()
        for commit, record in by_commit.items()
        if not record["resolved"]
    )


def record(
    instance: str, tasks_commit: str, resolved: bool, path: Path | None = None
) -> None:
    path = path or PATH
    records = load(path)
    records.setdefault(instance, {})[tasks_commit] = {
        "resolved": resolved,
        "checked_at": int(time.time() * 1000),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(records, indent=1, sort_keys=True), encoding="utf-8"
    )
    temporary.replace(path)
