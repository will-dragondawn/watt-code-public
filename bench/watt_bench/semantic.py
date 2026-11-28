"""The run's own semantic service (bench-library-tasks R16) and its cost per attempt (R17).

The watt-code contestant gets a service started from a copy of the user's config.toml in the run
directory and registered as `semantic` before its first session. What the service spends is not in
any session log: it is cut out of the service's usage.jsonl by the attempt's time window.
"""

from __future__ import annotations

import datetime
import json
import os
import subprocess
import time
import tomllib
from pathlib import Path

from watt_bench import machine
from watt_bench.dsh import Dsh, stop_group

START_TIMEOUT_S = 60
# The file the plugin's SWAPPED_OUT variable points at.
SWAPPED_OUT_NAME = "swapped-out.txt"
USAGE_KEYS = ("input_tokens", "cache_read_tokens", "output_tokens", "wall_ms")


class SemanticError(RuntimeError):
    """The run cannot have its semantic service; it does not go on without it."""


def config_dir() -> Path:
    """WATT_BENCH_SEMANTIC_DIR, holding the user's config.toml; SemanticError when unusable."""
    if not machine.SEMANTIC_DIR:
        raise SemanticError(
            "set WATT_BENCH_SEMANTIC_DIR to the directory with the semantic service's"
            " config.toml: the watt-code contestant needs the service"
        )
    directory = Path(machine.SEMANTIC_DIR).expanduser()
    if not (directory / "config.toml").is_file():
        raise SemanticError(f"{directory} has no config.toml")
    return directory


class SemanticService:
    def __init__(self) -> None:
        self.process: subprocess.Popen | None = None
        self.directory: Path | None = None
        self.url = ""

    def start(self, run_dir: Path, config_dir: Path) -> str:
        """Copy config.toml (mode 600) into run_dir/semantic and serve from there; the /mcp address."""
        self.directory = run_dir / "semantic"
        self.directory.mkdir(mode=0o700)
        copy = self.directory / "config.toml"
        descriptor = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write((config_dir / "config.toml").read_bytes())
        # --dir names the run directory on the command line: an interrupted run is cleaned up by it.
        with (run_dir / "semantic.log").open("ab") as log:
            self.process = subprocess.Popen(
                [
                    machine.semantic_python(),
                    "-m",
                    "semantic_service",
                    "--dir",
                    str(self.directory),
                    "--port",
                    "0",
                ],
                cwd=run_dir / "snapshot" / "packages" / "semantic-service",
                stdout=subprocess.PIPE,
                stderr=log,
                start_new_session=True,
            )
        os.set_blocking(self.process.stdout.fileno(), False)
        deadline = time.monotonic() + START_TIMEOUT_S
        printed = b""
        while b"\n" not in printed:
            if self.process.poll() is not None or time.monotonic() > deadline:
                self.stop()
                raise SemanticError(
                    "the semantic service did not start; see semantic.log in the run directory"
                )
            printed += self.process.stdout.read() or b""
            time.sleep(0.1)
        self.url = printed.split(b"\n", 1)[0].decode().strip()
        return self.url

    def reading_model(self) -> str:
        """The model the copied config names."""
        with (self.directory / "config.toml").open("rb") as handle:
            return str(tomllib.load(handle)["model"])

    def register(self, dsh: Dsh) -> None:
        dsh.manage(
            {
                "v": 2,
                "method": "addService",
                "defaultOn": True,
                "name": "semantic",
                "url": self.url,
                "headers": [],
            }
        )

    def stop(self) -> None:
        if self.process is not None:
            stop_group(self.process.pid)
            self.process.wait()
            self.process.stdout.close()
            self.process = None


def usage_between(path: Path, start_ms: int, end_ms: int) -> dict:
    """R17: rows with start_ms // 1000 * 1000 <= at <= end_ms;
    {calls, input_tokens, cache_read_tokens, output_tokens, wall_ms, swapped_out_calls}"""
    total = {"calls": 0, **dict.fromkeys(USAGE_KEYS, 0), "swapped_out_calls": 0}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return total
    for line in lines:
        row = json.loads(line)
        at_ms = int(datetime.datetime.fromisoformat(row["at"]).timestamp() * 1000)
        if not start_ms // 1000 * 1000 <= at_ms <= end_ms:
            continue
        total["calls"] += 1
        for key in USAGE_KEYS:
            total[key] += row.get(key) or 0
        if any(Path(f["path"]).name == SWAPPED_OUT_NAME for f in row["files"]):
            total["swapped_out_calls"] += 1
    return total
