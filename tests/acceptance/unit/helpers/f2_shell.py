"""Shared plumbing for the F2 shell unit tests.

`cell_with_sh(root)` gives a real Cell whose namespace holds `sh` bound to
`root`, with the server's real interrupt guard; `server(root)` gives that
server (never serving) so tests can drive its SIGINT handler directly.
"""

from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
RUNTIME = ROOT / "packages" / "runtime" / "watt_code_runtime"
if str(RUNTIME) not in sys.path:
    sys.path.insert(0, str(RUNTIME))

import background_calls  # noqa: E402, F401  (tests reach it as f2_shell.background_calls)
import commands_log  # noqa: E402, F401  (tests reach it as f2_shell.commands_log)
import files  # noqa: E402
import jobs  # noqa: E402
import server as runtime_server  # noqa: E402
import service_client  # noqa: E402, F401  (tests reach it as f2_shell.service_client)
import shell  # noqa: E402

RUNTIME_ID = "rt1_12345678-1234-4123-8123-123456789abc"
EXECUTION_ID = "ex1_87654321-4321-4123-8123-123456789abc"


class MemoryJournal:
    """Records what the Cell writes, so tests can find internal errors."""

    def __init__(self) -> None:
        self.records: list[tuple[str, str, str | None]] = []
        # The server puts commands.log and jobs/ next to the journal file.
        directory = tempfile.mkdtemp(prefix="f2-runtime-dir-")
        # Jobs may still write here until their test ends; remove it with the process.
        atexit.register(shutil.rmtree, directory, ignore_errors=True)
        self.current_path = str(Path(directory) / "runtime.jsonl")

    def write(self, kind: str, text: str, execution_id: str | None) -> None:
        self.records.append((kind, text, execution_id))


def server(root: str, journal: MemoryJournal | None = None) -> runtime_server.Server:
    """A Server whose `sh`, `sh_bg` and `jobs` are bound to ``root`` (the socket is never opened)."""
    journal = journal or MemoryJournal()
    # The manifest the host writes when no service is registered.
    services = Path(journal.current_path).with_name("services.json")
    services.write_text(
        '{"v": 2, "runtimeId": "%s", "services": []}' % RUNTIME_ID, encoding="utf-8"
    )
    instance = runtime_server.Server(
        RUNTIME_ID, "/nonexistent.sock", journal, str(services)
    )
    instance.cell.namespace["sh"] = shell.bind_sh(
        root,
        instance.defer_interrupts,
        commands_log=instance.commands_log,
        current_execution=lambda: instance.cell.execution_id,
    )
    instance.cell.namespace["sh_bg"], instance.cell.namespace["jobs"] = jobs.bind_sh_bg(
        root,
        instance.defer_interrupts,
        instance.commands_log,
        os.path.dirname(instance.commands_log.path),
        instance._job_ended,
        lambda: instance.cell.execution_id,
    )
    (
        instance.cell.namespace["read_file"],
        instance.cell.namespace["write_file"],
        instance.cell.namespace["edit_file"],
    ) = files.bind_files(root, instance.defer_interrupts)
    instance.cell.namespace["image_to_llm"] = files.bind_image_to_llm(
        root, instance.cell.deliver_image
    )
    return instance


def run(instance: runtime_server.Server, code: str) -> dict:
    return instance.cell.run(code, EXECUTION_ID, 2048)
