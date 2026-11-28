"""The list of every problem of a source, for browsing and picking (bench-library-tasks R4, R6).

Built on panda from stripped fields only and cached here per source and dataset revision; a
refresh is the only thing that fetches again.
"""

from __future__ import annotations

import json
from pathlib import Path

from watt_bench import machine, panda_link


class CatalogError(RuntimeError):
    pass


def _cached(kind: str) -> Path | None:
    found = sorted(machine.CACHE.glob(f"catalog-{kind}-*.json"))
    return found[-1] if found else None


def rows(kind: str, refresh: bool = False) -> list[dict]:
    """Cached under $WATT_BENCH_HOME/cache/catalog-<kind>-<revision>.json (R4).
    swe-bench-lite row: {id, repo, problem_statement}
    commit0 row:        {id, repo, original_repo, src_dir, spec_files: [path, ...]}"""
    path = _cached(kind)
    if path is None or refresh:
        listed = panda_link.catalog(kind)
        machine.CACHE.mkdir(parents=True, exist_ok=True)
        fresh = machine.CACHE / f"catalog-{kind}-{listed['dataset_revision']}.json"
        fresh.write_text(json.dumps(listed, ensure_ascii=False), encoding="utf-8")
        # One catalog per source: create() takes its revision from the file that is here.
        for old in machine.CACHE.glob(f"catalog-{kind}-*.json"):
            if old != fresh:
                old.unlink()
        path = fresh
    return json.loads(path.read_text(encoding="utf-8"))["rows"]


def revision(kind: str) -> str:
    """The dataset revision of the cached catalog; problem sets are created at this one (R5)."""
    path = _cached(kind)
    if path is None:
        raise CatalogError(f"no cached catalog for {kind}: list the problems first")
    return json.loads(path.read_text(encoding="utf-8"))["dataset_revision"]


def search(rows: list[dict], text: str, repo: str | None) -> list[dict]:
    """Case-insensitive substring over id, repo and problem_statement (R6)."""
    needle = text.casefold()
    return [
        row
        for row in rows
        if (repo is None or row["repo"] == repo)
        and any(
            needle in row.get(field, "").casefold()
            for field in ("id", "repo", "problem_statement")
        )
    ]
