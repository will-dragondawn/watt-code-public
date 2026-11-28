"""The instructions a service hands out with its function list (service-instructions R1, R2).

A service puts `{"v": 1, "sections": [{"id", "title", "text"}, ...]}` under
`INSTRUCTIONS_KEY` in the `_meta` of its `tools/list` result. This is the one
place that judges it: a value that does not have exactly this shape is not
used at all, and the first problem found is the reason.
"""

from __future__ import annotations

import json
import re

from mcp_http import INSTRUCTIONS_KEY

SECTION_ID = re.compile(r"[a-z][a-z0-9-]*")
SECTION_ID_MAX = 64

MESSAGES = {
    "not_object": "instructions: not an object",
    "unknown_key": 'instructions: unknown key "{key}"',
    "missing_key": 'instructions: missing "{key}"',
    "version": "instructions: unsupported version {v}",
    "not_list": "instructions: sections must be a list",
    "section": "instructions: section {i} is not an object",
    "section_key": 'instructions: section {i} has an unknown or missing key "{key}"',
    "id": "instructions: section {i}: id must match [a-z][a-z0-9-]* and have at most 64 characters",
    "duplicate": 'instructions: section {i}: id "{id}" is used twice',
    "title": "instructions: section {i}: title must be one non-empty line",
    "text": "instructions: section {i}: text must be a non-empty string",
}
_KEYS = ("v", "sections")
_SECTION_KEYS = {"id", "title", "text"}


class InstructionsError(Exception):
    """The instructions cannot be used; the message is one of MESSAGES, already formatted."""


def _fail(problem: str, **values: object) -> InstructionsError:
    return InstructionsError(MESSAGES[problem].format(**values))


def read_instructions(meta: dict) -> list[dict] | None:
    """None when the key is absent; else the sections, each {id, title, text}, in the service's order.

    Raises InstructionsError with the first problem.
    """
    if INSTRUCTIONS_KEY not in meta:
        return None
    value = meta[INSTRUCTIONS_KEY]
    if not isinstance(value, dict):
        raise _fail("not_object")
    for key in sorted(value):
        if key not in _KEYS:
            raise _fail("unknown_key", key=key)
    for key in _KEYS:
        if key not in value:
            raise _fail("missing_key", key=key)
    version = value["v"]
    if isinstance(version, bool) or version != 1:
        raise _fail("version", v=json.dumps(version, ensure_ascii=False))
    if not isinstance(value["sections"], list):
        raise _fail("not_list")
    sections: list[dict] = []
    seen: set[str] = set()
    for i, section in enumerate(value["sections"], start=1):
        if not isinstance(section, dict):
            raise _fail("section", i=i)
        # Unknown keys first, then missing ones, each in sorted order.
        for key in sorted(set(section) - _SECTION_KEYS) + sorted(
            _SECTION_KEYS - set(section)
        ):
            raise _fail("section_key", i=i, key=key)
        ident, title, text = section["id"], section["title"], section["text"]
        if (
            not isinstance(ident, str)
            or not SECTION_ID.fullmatch(ident)
            or len(ident) > SECTION_ID_MAX
        ):
            raise _fail("id", i=i)
        if ident in seen:
            raise _fail("duplicate", i=i, id=ident)
        seen.add(ident)
        if (
            not isinstance(title, str)
            or not title.strip()
            or "\n" in title
            or "\r" in title
        ):
            raise _fail("title", i=i)
        if not isinstance(text, str) or not text.strip():
            raise _fail("text", i=i)
        sections.append({"id": ident, "title": title, "text": text})
    return sections
