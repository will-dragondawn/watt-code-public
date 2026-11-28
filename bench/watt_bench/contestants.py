"""Contestant definitions (R4, R5).

A contestant is a name, a DSH profile patch, an opening action and whether a
goal follows the prompt. The patch may only add plugin entries (insert) or
switch entries off (disabled); config overrides and anything touching the
model, sampling or compaction are refused. Patch files are written in JSON,
which is valid YAML for DSH's loader and needs no parser here.

A single-agent contestant (bench-library-tasks R14) inserts a copy of a preset
the target DSH ships. That copy keeps the preset's YAML (its `!!js` expressions
have no JSON form), so it is not parsed: it is accepted only when it is, byte
for byte, what single_agent_copy() makes from the target DSH's own preset file.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from watt_bench import machine

SETUPS = ("none", "watt-runtime")
PRESET_FILES = "packages/bundle/web-app/presets"
# Preset entries a single-agent copy leaves out: the subagent and workflow group, web tools, ask_user.
SINGLE_AGENT_DROPPED = ("delegation", "tool-web", "tool-ask-user")
WEB_OFF = "".join(
    f"- id: {entry}\n  disabled: true\n"
    for entry in (
        "tool-web",
        "web-search-deepseek",
        "web-fetch-http",
        "web-deepseek-api",
    )
)
_PRESET_ENTRY = re.compile(r"^ {10}- id: (\S+)$")
# The PTC executor with its own retained runtime, in one realm so the preset's runtime is the one it uses.
PERSISTENT_PTC = """\
          - id: ptc-persistent
            name: cordis:group
            group: true
            isolate:
              ptcRuntime: true
            config:
              - id: ptc-runtime-persistent
                name: '@deepseek-ai/dsh-ptc-runtime-node'
                config:
                  executionMode: persistent-in-memory
              - id: tool-executor-ptc
                name: '@deepseek-ai/dsh-tool-executor-ptc'
"""
# the single-agent copies a contestant patch may be: (shipped preset, persistent PTC runtime)
SINGLE_AGENT_COPIES = (("standard", False), ("ptc", True), ("ptc", False))
DEFAULT_PRESET = "standard"  # the web template's agent-preset-registry default
_KEYS = {"v", "name", "profile_patch", "setup", "goal_after_prompt"}
# Optional: watt-code swap settings, set through the management API before the first session; the
# plugin validates them.
_OPTIONAL = {"swap_settings"}
_FORBIDDEN = re.compile(
    r"(^|[-/@_])(llm|model|models|sampling|compaction)([-/_]|$)", re.I
)
PLACEHOLDERS = ("${SNAPSHOT}", "${PYTHON}", "${OLD_HOME}")


class ContestantError(ValueError):
    """A contestant definition that must not be used."""


@dataclass(frozen=True)
class Contestant:
    name: str
    setup: str
    goal_after_prompt: bool
    patch_template: str
    patch_sha256: str
    # Set for a single-agent copy, whose YAML patch is not parsed.
    copied_preset: str | None = None
    swap_settings: dict | None = None

    @property
    def preset(self) -> str:
        """The agent preset the patch inserts, else DSH's shipped default preset."""
        if self.copied_preset:
            return self.copied_preset
        for entry in json.loads(self.patch_template):
            for inserted in entry.get("insert", []):
                if inserted.get("name") == "@deepseek-ai/dsh-agent-preset":
                    return inserted["config"]["id"]
        return DEFAULT_PRESET

    def render_patch(self, snapshot: Path, python: str, old_home: str) -> str:
        text = self.patch_template
        for placeholder, value in zip(PLACEHOLDERS, (str(snapshot), python, old_home)):
            text = text.replace(placeholder, json.dumps(value)[1:-1])
        return text


def _check_entry(entry: object, where: str) -> None:
    if not isinstance(entry, dict):
        raise ContestantError(f"{where}: patch entries must be objects")
    for field in ("id", "name"):
        value = entry.get(field)
        if isinstance(value, str) and _FORBIDDEN.search(value):
            raise ContestantError(
                f"{where}: {field} {value!r} touches the model, sampling or compaction"
            )


def check_patch(entries: object, where: str) -> None:
    if not isinstance(entries, list):
        raise ContestantError(f"{where}: the patch must be a list of entries")
    for entry in entries:
        _check_entry(entry, where)
        keys = set(entry)
        if keys == {"insert"}:
            if not isinstance(entry["insert"], list):
                raise ContestantError(f"{where}: insert must be a list")
            for inserted in entry["insert"]:
                _check_entry(inserted, where)
                if not set(inserted) <= {"id", "name", "config"} or not {
                    "id",
                    "name",
                } <= set(inserted):
                    raise ContestantError(
                        f"{where}: an inserted entry has id, name and optional config only"
                    )
        elif keys == {"id", "disabled"}:
            if not isinstance(entry["disabled"], bool):
                raise ContestantError(f"{where}: disabled must be a boolean")
        else:
            raise ContestantError(
                f"{where}: only insert lists and disabled switches are allowed, got {sorted(keys)}"
            )


def single_agent_copy(preset_text: str, source: str, persistent_ptc: bool) -> str:
    """The profile patch of a single-agent contestant: web tools off, plus the shipped preset `source`
    under the id `<source>-single` with the SINGLE_AGENT_DROPPED entries cut out and nothing else
    changed, except that persistent_ptc gives the PTC executor a retained runtime (R14)."""
    kept, dropping = [], False
    for line in preset_text.splitlines(keepends=True):
        entry = _PRESET_ENTRY.match(line.rstrip("\n"))
        if entry:
            dropping = entry.group(1) in SINGLE_AGENT_DROPPED or (
                persistent_ptc and entry.group(1) == "tool-executor-ptc"
            )
            if dropping and entry.group(1) == "tool-executor-ptc":
                kept.append(PERSISTENT_PTC)
        if not dropping:
            kept.append(line)
    body = "".join(kept)
    for old, new in (
        (f"    - id: preset-{source}\n", f"    - id: preset-{source}-single\n"),
        (f"        id: {source}\n", f"        id: {source}-single\n"),
    ):
        if body.count(old) != 1:
            raise ContestantError(
                f"the shipped preset {source} has no single line {old!r}"
            )
        body = body.replace(old, new)
    return WEB_OFF + body


def copied_preset(template: str, target: Path) -> str:
    """The preset id of a single-agent copy, or ContestantError when template is not one."""
    for source, persistent_ptc in SINGLE_AGENT_COPIES:
        shipped = (target / PRESET_FILES / f"{source}.patch.yml").read_text("utf-8")
        if template == single_agent_copy(shipped, source, persistent_ptc):
            return f"{source}-single"
    raise ContestantError(
        "the patch is neither JSON nor a single-agent copy of a preset this target DSH ships"
    )


def with_entries(patch: str, entries: list[dict]) -> str:
    """The rendered patch with more entries at its end (the run's provider plugins)."""
    try:
        return json.dumps(json.loads(patch) + entries, indent=1)
    except json.JSONDecodeError:
        # A YAML patch is a block sequence; each JSON entry is one more item of it.
        return patch + "".join(f"- {json.dumps(entry)}\n" for entry in entries)


def load(directory: Path, name: str, target: Path | None = None) -> Contestant:
    path = directory / f"{name}.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ContestantError(f"{path}: {error}") from None
    if (
        not isinstance(record, dict)
        or not _KEYS <= set(record) <= _KEYS | _OPTIONAL
        or record["v"] != 1
    ):
        raise ContestantError(
            f"{path}: expected v 1 with keys {sorted(_KEYS)}, optionally {sorted(_OPTIONAL)}"
        )
    swap = record.get("swap_settings")
    if swap is not None and (
        not isinstance(swap, dict) or record["setup"] != "watt-runtime"
    ):
        raise ContestantError(
            f"{path}: swap_settings must be an object, for watt-runtime only"
        )
    if (
        record["name"] != name
        or record["setup"] not in SETUPS
        or not isinstance(record["goal_after_prompt"], bool)
    ):
        raise ContestantError(f"{path}: bad name, setup or goal_after_prompt")
    patch_path = directory / record["profile_patch"]
    template = patch_path.read_text(encoding="utf-8")
    copied = None
    try:
        entries = json.loads(template)
    except json.JSONDecodeError:
        try:
            copied = copied_preset(template, target or machine.target_dsh())
        except (ContestantError, RuntimeError, OSError) as error:
            raise ContestantError(f"{patch_path}: {error}") from None
    else:
        check_patch(entries, str(patch_path))
    return Contestant(
        name=name,
        setup=record["setup"],
        goal_after_prompt=record["goal_after_prompt"],
        patch_template=template,
        patch_sha256=hashlib.sha256(template.encode("utf-8")).hexdigest(),
        copied_preset=copied,
        swap_settings=swap,
    )
