#!/usr/bin/env python3
"""This repository is public: tracked text names no machine path, private address or account.

Fails on an absolute path under a volume or a named home directory, a private
IPv4 address, and the names in NAMES. A one-letter user (`/Users/x/`) is a test
value and passes. `bench/problem-sets/` holds upstream issue texts and is not read.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

NAMES = (
    "Ray" + "Cue",
    "Tofu" + " Projects",
    "github" + "-business",
    "will" + "-dragondawn",
)
PATTERN = re.compile(
    r"/Volumes" + "/"
    r"|/Users/[A-Za-z0-9._-]{2,}"
    r"|/home/[a-z][a-z0-9._-]+/"
    r"|\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b"
    r"|" + "|".join(re.escape(name) for name in NAMES)
)
SKIP_PREFIX = "bench/problem-sets/"


def line_problems(text: str) -> list[tuple[int, str]]:
    return [
        (number, line.strip()[:100])
        for number, line in enumerate(text.splitlines(), 1)
        if PATTERN.search(line)
    ]


def problems(root: Path) -> list[str]:
    listed = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        capture_output=True,
        text=True,
        check=False,
    )
    found = []
    for name in sorted(filter(None, listed.stdout.split("\0"))):
        path = root / name
        if name.startswith(SKIP_PREFIX) or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        found += [f"{name}:{number}: {line}" for number, line in line_problems(text)]
    return found


def main(argv: list[str] | None = None) -> int:
    root = Path(argv[0]) if argv else Path(__file__).resolve().parents[1]
    found = problems(root)
    for line in found:
        print(f"check_public_text: {line}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
