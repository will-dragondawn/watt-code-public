#!/usr/bin/env python3
"""R19: product code never refers to the bench. Fails on any reference to bench/ or watt_bench under packages/."""

from __future__ import annotations

import re
import sys
from pathlib import Path

PATTERN = re.compile(r"\bwatt_bench\b|(^|[\"'/\s])bench/|\bimport bench\b|from bench\b")
SUFFIXES = {".py", ".ts", ".mts", ".js", ".json", ".yml", ".yaml", ".sh"}
SKIP = {"node_modules", "dist", "__pycache__", ".venv"}


def problems(root: Path) -> list[str]:
    found = []
    for path in sorted((root / "packages").rglob("*")):
        if not path.is_file() or path.suffix not in SUFFIXES or SKIP & set(path.parts):
            continue
        for number, line in enumerate(
            path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
        ):
            if PATTERN.search(line):
                found.append(f"{path.relative_to(root)}:{number}: {line.strip()[:100]}")
    return found


def main(argv: list[str] | None = None) -> int:
    root = Path(argv[0]) if argv else Path(__file__).resolve().parents[1]
    found = problems(root)
    for line in found:
        print(f"check_bench_boundary: {line}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
