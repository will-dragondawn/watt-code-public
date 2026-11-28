"""The service's config file: the only place that reads it.

The file holds the provider's key. Nothing here puts a value of the file into
an error text; an error names the key that is wrong.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from .reading.config import (
    DEFAULT_MAX_CONCURRENCY,
    MAX_TOTAL_INPUT_BYTES,
    ConfigurationError,
    Settings,
)

DEFAULT_DIRECTORY = Path.home() / ".watt-code" / "semantic"
FILE_NAME = "config.toml"
SAMPLE = """\
# config.toml  (it holds a key: chmod 600)
base_url = "https://api.deepseek.com/beta"   # required
model = "deepseek-flash"                     # required, sent to the provider as it is
api_key = "sk-..."                           # required
context_window = 1000000                     # required, tokens
strict_tools = true                          # optional, default false: tool schemas carry strict, without the length limits
extra_body = { thinking = { type = "disabled" } }   # optional, default empty: merged into the request body
max_input_bytes = 10485760                   # optional, default 10 MiB
max_concurrency = 8                          # optional, default 8
"""

_REQUIRED = {"base_url": str, "model": str, "api_key": str, "context_window": int}
_OPTIONAL = {
    "strict_tools": (bool, False),
    "extra_body": (dict, {}),
    "max_input_bytes": (int, MAX_TOTAL_INPUT_BYTES),
    "max_concurrency": (int, DEFAULT_MAX_CONCURRENCY),
}
_TYPE_NAMES = {str: "a string", int: "an integer", bool: "true or false", dict: "a table"}  # fmt: skip


class SettingsError(Exception):
    """The service cannot start with this directory; the text says why."""


@dataclass(frozen=True)
class ServiceSettings:
    directory: Path
    reading: Settings
    max_input_bytes: int


def load(directory: Path) -> ServiceSettings:
    path = directory / FILE_NAME
    if not directory.is_dir():
        raise SettingsError(
            f"the service directory {directory} does not exist; create it and put "
            f"a {FILE_NAME} like this into it:\n\n{SAMPLE}"
        )
    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
    except FileNotFoundError:
        raise SettingsError(
            f"{path} does not exist; it looks like this:\n\n{SAMPLE}"
        ) from None
    except OSError as error:
        raise SettingsError(f"{path} cannot be read: {error.strerror}") from None
    except tomllib.TOMLDecodeError:
        # The parser's message can quote the line, and the line can hold the key.
        raise SettingsError(f"{path} is not valid TOML") from None

    unknown = sorted(set(raw) - set(_REQUIRED) - set(_OPTIONAL))
    if unknown:
        raise SettingsError(f"{path} has unknown keys: {', '.join(unknown)}")
    missing = [key for key in _REQUIRED if key not in raw]
    if missing:
        raise SettingsError(f"{path} lacks required keys: {', '.join(missing)}")
    values = {key: default for key, (_, default) in _OPTIONAL.items()} | raw
    kinds = _REQUIRED | {key: kind for key, (kind, _) in _OPTIONAL.items()}
    for key, kind in kinds.items():
        # bool is an int in Python; an integer setting must not accept true.
        if not isinstance(values[key], kind) or (
            kind is int and isinstance(values[key], bool)
        ):
            raise SettingsError(f"{path}: {key} must be {_TYPE_NAMES[kind]}")
    for key in ("base_url", "model", "api_key"):
        if not values[key].strip():
            raise SettingsError(f"{path}: {key} must not be empty")
    if values["max_input_bytes"] < 1:
        raise SettingsError(f"{path}: max_input_bytes must be at least 1")
    try:
        reading = Settings(
            base_url=values["base_url"],
            model=values["model"],
            api_key=values["api_key"],
            context_window=values["context_window"],
            strict_tools=values["strict_tools"],
            extra_body=values["extra_body"],
            max_concurrency=values["max_concurrency"],
        )
    except ConfigurationError as error:
        raise SettingsError(f"{path}: {error}") from None
    return ServiceSettings(
        directory=directory, reading=reading, max_input_bytes=values["max_input_bytes"]
    )
