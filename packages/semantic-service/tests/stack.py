"""A running service with a scripted provider behind it, for the offline tests.

``Stack`` starts ``fake_provider.py`` and ``python -m semantic_service`` as two
processes on the service's environment, with a fresh service directory; calls
go through the runtime's own client (``mcp_http``) and the host's relay
(``tests/support/relay.py``), the way a runtime makes them. The test process itself must already be on that environment
(``environment.enter()``): the client needs httpx2.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

import environment

sys.path.insert(0, str(environment.ROOT / "packages" / "runtime" / "watt_code_runtime"))
sys.path.insert(0, str(environment.ROOT / "tests" / "support"))
import mcp_http  # noqa: E402
from relay import Relay  # noqa: E402

KEY = "sk-CREDENTIAL-SENTINEL-7f3a"
TESTS = Path(__file__).resolve().parent


def toml(values: dict) -> str:
    return "".join(f"{key} = {json.dumps(value)}\n" for key, value in values.items())


def numbered(lines: int, marks: dict[int, str], prefix: str = "filler") -> str:
    """``lines`` numbered lines; ``marks`` replaces the text of some (0-based)."""
    rows = [f"{prefix} line {index:05d}" for index in range(lines)]
    for index, text in marks.items():
        rows[index] = text
    return "\n".join(rows) + "\n"


def start(command: list[str], **options) -> tuple[subprocess.Popen, str]:
    """Start a process that prints its address as its first stdout line."""
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=environment.PACKAGE,
        **options,
    )
    line = process.stdout.readline().strip()
    if not line:
        raise RuntimeError(f"{command[-1]} did not start: {process.stderr.read()}")
    return process, line


class Stack:
    def __init__(self, script: dict, **config: object) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.directory = self.root / "service"
        self.directory.mkdir()
        (self.root / "script.json").write_text(json.dumps(script), encoding="utf-8")
        self.provider, self.provider_url = start(
            [sys.executable, str(TESTS / "fake_provider.py"), str(self.root / "script.json")]
        )  # fmt: skip
        values = {
            "base_url": self.provider_url,
            "model": "configured-model",
            "api_key": KEY,
            "context_window": 40_000,
            **config,
        }
        (self.directory / "config.toml").write_text(toml(values), encoding="utf-8")
        self.service, self.url = start(
            [sys.executable, "-m", "semantic_service", "--dir", str(self.directory), "--port", "0"]
        )  # fmt: skip
        self.relay = Relay({"semantic": self.url})
        # What mcp_http takes: the relay socket, the service name and its registration.
        self.address = self.relay.address("semantic")
        self.output: tuple[str, str] | None = None

    def write(self, name: str, text: str) -> str:
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def ask(self, question: str, files: list, timeout: float | None = None) -> dict:
        """The raw ``tools/call`` result; ``TimeoutError`` when ``timeout`` cancels it.

        An item of ``files`` is a path (the whole file) or ``(path, sections)``
        with sections as ``[line_start, line_end]`` pairs.
        """
        call = mcp_http.call_tool(
            self.address, "ask", {"question": question, "files": [file(item) for item in files]}
        )  # fmt: skip
        return asyncio.run(asyncio.wait_for(call, timeout))

    def usage(self) -> list[dict]:
        path = self.directory / "usage.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def provider_log(self) -> list[dict]:
        with urllib.request.urlopen(self.provider_url + "/log") as response:
            return json.load(response)

    def stop(self) -> tuple[str, str]:
        """Stop both processes; the service's whole stdout (after its address) and stderr."""
        if self.output is None:
            self.relay.stop()
            self.service.terminate()
            self.output = self.service.communicate(timeout=10)
            self.provider.terminate()
            self.provider.communicate(timeout=10)
            self.temporary.cleanup()
        return self.output


def file(item) -> dict:
    if isinstance(item, str):
        return {"path": item}
    path, sections = item
    return {
        "path": path,
        "sections": [{"line_start": a, "line_end": b} for a, b in sections],
    }


def error_text(result: dict) -> str:
    assert result.get("isError") is True, result
    return result["content"][0]["text"]
