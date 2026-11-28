"""usage.jsonl in the service directory: one line per ``ask``, however it ended.

A line says what was read and what it cost, never the question, the answer or
any file content.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

FILE_NAME = "usage.jsonl"


def append(directory: Path, record: dict) -> None:
    """Append one line with a single write, so concurrent lines never interleave."""
    line = json.dumps({"v": 1, **record}, ensure_ascii=False) + "\n"
    descriptor = os.open(
        directory / FILE_NAME, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600
    )
    try:
        os.write(descriptor, line.encode())
    finally:
        os.close(descriptor)
