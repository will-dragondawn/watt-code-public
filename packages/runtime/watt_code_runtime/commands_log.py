"""`commands.log`: every sh / sh_bg command's start, output and end, for people.

Plain text, one line per event, in the runtime directory next to
`runtime.jsonl`, which it never touches. Rotates at ROTATE_BYTES to
`commands.log.1`, keeping only the two. A write failure is reported on the
runtime's real stderr and never affects the command.
"""

from __future__ import annotations

import os
import threading
from datetime import UTC, datetime

FILE_NAME = "commands.log"
ROTATED_NAME = "commands.log.1"
ROTATE_BYTES = 10 * 1024 * 1024
# Output without a newline is logged in segments of at most this many bytes.
LINE_LIMIT_BYTES = 64 * 1024


class CommandsLog:
    def __init__(self, directory: str) -> None:
        self.path = os.path.join(directory, FILE_NAME)
        self.rotated_path = os.path.join(directory, ROTATED_NAME)
        self._lock = threading.Lock()
        # A duplicate of the real stderr: cell capture pipes must not swallow alerts.
        self._alert_fd = os.dup(2)
        self._handle = None
        self._size = 0

    def write(self, command_id: str, execution_id: str | None, event: str) -> None:
        """Append `<time> <command id> <execution id> <event>` as one line."""
        time = datetime.now(UTC).isoformat(timespec="microseconds")
        line = f"{time} {command_id} {execution_id or '-'} {event}".replace("\n", "\\n")
        payload = (line + "\n").encode("utf-8", "replace")
        with self._lock:
            try:
                if self._handle is None:
                    self._handle = open(self.path, "ab", buffering=0)
                    self._size = self._handle.tell()
                if self._size and self._size + len(payload) > ROTATE_BYTES:
                    self._handle.close()
                    os.replace(self.path, self.rotated_path)
                    self._handle = open(self.path, "ab", buffering=0)
                    self._size = 0
                self._handle.write(payload)
                self._size += len(payload)
            except OSError as error:
                self._handle = None
                try:
                    os.write(
                        self._alert_fd,
                        f"watt-code runtime: commands.log: {error}\n".encode(),
                    )
                except OSError:
                    pass


class LineWriter:
    """Turn arbitrary byte chunks into one log line per text line (`out|` / `err|`).

    A line longer than LINE_LIMIT_BYTES becomes several log lines with the same
    command id, so output without newlines neither piles up in memory nor
    outgrows the rotation limit.
    """

    def __init__(
        self, log: CommandsLog, command_id: str, execution_id: str | None, tag: str
    ) -> None:
        self._log = log
        self._command_id = command_id
        self._execution_id = execution_id
        self._tag = tag
        self._pending = b""

    def feed(self, data: bytes) -> None:
        self._pending += data
        *lines, self._pending = self._pending.split(b"\n")
        for line in lines:
            self._emit(line)
        while len(self._pending) > LINE_LIMIT_BYTES:
            cut = _boundary(self._pending, LINE_LIMIT_BYTES)
            self._write(self._pending[:cut])
            self._pending = self._pending[cut:]

    def flush(self) -> None:
        """Log an unfinished last line now; later output starts a new line."""
        if self._pending:
            self._emit(self._pending)
            self._pending = b""

    def _emit(self, line: bytes) -> None:
        while len(line) > LINE_LIMIT_BYTES:
            cut = _boundary(line, LINE_LIMIT_BYTES)
            self._write(line[:cut])
            line = line[cut:]
        self._write(line)

    def _write(self, segment: bytes) -> None:
        text = segment.decode("utf-8", "replace")
        self._log.write(self._command_id, self._execution_id, f"{self._tag}| {text}")


def _boundary(data: bytes, limit: int) -> int:
    """The largest cut <= limit that does not split a UTF-8 character."""
    cut = limit
    while cut > limit - 3 and data[cut] & 0xC0 == 0x80:
        cut -= 1
    return cut
