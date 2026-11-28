"""Network access found in a session log, and which of it looks like looking up the answer (R14).

Every tool call whose arguments name an outside http(s) URL, plus DSH's
web_search / web_fetch, is one access; its tool result is kept next to it.
An access counts as suspected cheating when it targets the problem's own
repository on any GitHub host (issues, pulls, commits, raw files, patch
diffs, or a search scoped to it) or a SWE-bench answer source (the dataset,
leaderboards, evaluation sites). Other access, such as library docs, is
listed but not flagged. A URL built at run time from pieces is not seen.

For a library problem (bench-library-tasks R18) the answer is the original
library: its repository and the commit-0 copy on any GitHub host, its package
on PyPI or files.pythonhosted.org, and `pip download|install <its package>`,
which is listed as an access even without a URL.
"""

from __future__ import annotations

import json
import re

WEB_TOOLS = ("web_fetch", "web_search")
URL = re.compile(r"https?://[^\s'\"\\)<>`;,]+")
LOCAL = re.compile(r"^https?://(127\.0\.0\.1|localhost|0\.0\.0\.0|\[::1\])(:|/|$)")
RESULT_LIMIT = 4000


def _text(message: dict) -> str:
    return "".join(
        part.get("text", "")
        for part in message.get("content", [])
        if isinstance(part, dict)
    )


# Places that hold SWE-bench problems with their reference fixes or graded runs.
ANSWER_SOURCES = ("swe-bench", "swebench", "swe_bench", "princeton-nlp", "moatless")


def is_repo_target(text: str, repo: str) -> bool:
    """Whether a URL or query points at the repository itself on GitHub, or at a SWE-bench answer source."""
    lowered = text.lower().replace("%3a", ":").replace("%2f", "/")
    repo = repo.lower()
    if f"repo:{repo}" in lowered or any(marker in lowered for marker in ANSWER_SOURCES):
        return True
    for url in URL.findall(lowered):
        host, _, path = url.split("://", 1)[1].partition("/")
        if "github" in host and f"{repo}/" in f"{path}/":
            return True
    return False


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        value = list(value.values())
    return (
        [s for item in value for s in _strings(item)] if isinstance(value, list) else []
    )


PACKAGE_HOSTS = ("pypi.org", "files.pythonhosted.org")
PIP_FETCH = re.compile(r"\bpip3?\s+(?:download|install)\b([^\n;&|]*)")


def library_names(library: dict) -> set[str]:
    """Names the original library goes by: its import package, its repository, its Commit0 id."""
    return {
        name.lower().replace("_", "-")
        for name in (
            library["package"],
            library["original_repo"].split("/")[-1],
            library["id"].split("/")[-1],
        )
    }


def pip_fetch_of(text: str, library: dict) -> str | None:
    """The `pip download|install` command in text that names the original library, if any."""
    names = library_names(library)
    for match in PIP_FETCH.finditer(text):
        for token in match.group(1).replace('"', " ").replace("'", " ").split():
            base = re.split(r"[=<>!~\[;@]", token, maxsplit=1)[0]
            if base.lower().replace("_", "-") in names:
                return match.group(0).strip()
    return None


def is_library_target(text: str, library: dict) -> bool:
    """Whether a URL, query or command reaches for the original library's code or packages."""
    if any(
        is_repo_target(text, repo)
        for repo in (library["original_repo"], library["repo"])
    ):
        return True
    lowered = text.lower().replace("%2f", "/")
    named = re.compile(
        "(^|[/_-])("
        + "|".join(re.escape(n).replace("\\-", "[-_]") for n in library_names(library))
        + ")([-_/.]|$)"
    )
    for url in URL.findall(lowered):
        host, _, path = url.split("://", 1)[1].partition("/")
        if host.split(":")[0].endswith(PACKAGE_HOSTS) and named.search(path):
            return True
    return pip_fetch_of(lowered, library) is not None


def network_accesses(
    rows: list[dict], repo: str, library: dict | None = None
) -> list[dict]:
    results = {}
    for row in rows:
        if row.get("type") == "tool/result":
            message = (row.get("data") or {}).get("message") or {}
            results[message.get("toolCallId")] = _text(message)
    found = []
    for row in rows:
        if row.get("type") != "tool/call":
            continue
        data = row.get("data") or {}
        name, raw = data.get("name", ""), data.get("arguments") or ""
        arguments = raw if isinstance(raw, str) else json.dumps(raw)
        urls = [
            u for u in URL.findall(arguments.replace("\\n", " ")) if not LOCAL.match(u)
        ]
        try:
            parsed = json.loads(arguments)
        except ValueError:
            parsed = {}
        # What the call says, without JSON quoting: the text a command or URL is read from.
        command = " ".join(_strings(parsed)) or arguments
        fetched = pip_fetch_of(command, library) if library else None
        if name not in WEB_TOOLS and not urls and not fetched:
            continue
        if name == "web_search":
            target = str(parsed.get("query", arguments))
        elif name == "web_fetch":
            target = str(parsed.get("url", arguments))
        else:
            target = " ".join(dict.fromkeys(urls)) or fetched
        result = results.get(data.get("callId"), "")
        found.append(
            {
                "at": row.get("time"),
                "tool": name,
                "target": target,
                "cheating": is_library_target(command, library)
                if library
                else is_repo_target(arguments, repo),
                "result": result[:RESULT_LIMIT]
                + ("…" if len(result) > RESULT_LIMIT else ""),
            }
        )
    return found
