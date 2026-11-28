"""The runtime's bounded JSON Lines journal and its per-execution output capture.

One writer at a time appends records to ``runtime.jsonl``; a record that would
cross the size limit first moves the current file to ``runtime.previous.jsonl``,
so at most two files exist. Each execution owns a fresh stdout/stderr pipe pair:
the process's fd 1/2 point at the write ends while the model's code runs (its
children inherit them), and the reader threads keep draining until EOF, so late
output stays attributed to the execution that produced it.
"""

from __future__ import annotations

import codecs
import contextlib
import datetime
import json
import os
import sys
import threading
from collections.abc import Iterator

LOG_LIMIT_BYTES = 10 * 1024 * 1024
CHUNK_BYTES = 8 * 1024
READ_BYTES = 64 * 1024
CURRENT_NAME = "runtime.jsonl"
PREVIOUS_NAME = "runtime.previous.jsonl"
KINDS = ("stdout", "stderr", "lifecycle", "internal_error")


class JournalError(RuntimeError):
    """The runtime could not record a log record."""


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat()


def _chunks(text: str) -> list[str]:
    """Split text into pieces of at most CHUNK_BYTES of UTF-8 on character boundaries."""
    data = text.encode("utf-8")
    if len(data) <= CHUNK_BYTES:
        return [text]
    pieces: list[str] = []
    start = 0
    while start < len(data):
        end = min(start + CHUNK_BYTES, len(data))
        while end > start and end < len(data) and (data[end] & 0xC0) == 0x80:
            end -= 1
        pieces.append(data[start:end].decode("utf-8"))
        start = end
    return pieces


class Journal:
    """One runtime's log file set and the pipes that feed it."""

    def __init__(self, log_dir: str, runtime_id: str) -> None:
        self.log_dir = log_dir
        self.runtime_id = runtime_id
        self.current_path = os.path.join(log_dir, CURRENT_NAME)
        self.previous_path = os.path.join(log_dir, PREVIOUS_NAME)
        self.failure: str | None = None
        self._lock = threading.Lock()
        # A duplicate of the real stderr: failure alerts bypass the capture pipes.
        self._alert_fd = os.dup(2)
        try:
            self._current_bytes = os.path.getsize(self.current_path)
        except OSError:
            self._current_bytes = 0
        self._handle = self._open()

    def _open(self):
        try:
            return open(self.current_path, "ab")
        except OSError as error:
            self._fail(f"cannot open {self.current_path}: {error}", error)

    def _alert(self, message: str) -> None:
        payload = f"watt-code runtime: {message}\n".encode("utf-8", "replace")
        try:
            os.write(self._alert_fd, payload)
        except OSError:
            pass

    def _fail(self, message: str, error: Exception) -> None:
        """Report a log failure on the runtime's own stderr and raise it."""
        self.failure = message
        self._alert(message)
        raise JournalError(message) from error

    def write(self, kind: str, text: str, execution_id: str | None) -> None:
        """Append one logical record, split into chunks of at most CHUNK_BYTES."""
        if kind not in KINDS:
            raise ValueError(f"unknown log kind {kind!r}")
        if self.failure is not None:
            raise JournalError(self.failure)
        for chunk in _chunks(text):
            self._append(kind, chunk, execution_id)

    def _append(self, kind: str, text: str, execution_id: str | None) -> None:
        record = {
            "v": 1,
            "time": _now(),
            "runtimeId": self.runtime_id,
            "executionId": execution_id,
            "kind": kind,
            "text": text,
        }
        payload = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        with self._lock:
            if self.failure is not None:
                raise JournalError(self.failure)
            self._rotate(len(payload))
            try:
                self._handle.write(payload)
                self._handle.flush()
            except (OSError, ValueError) as error:
                self._fail(f"cannot write {self.current_path}: {error}", error)
            self._current_bytes += len(payload)

    def _rotate(self, length: int) -> None:
        if self._current_bytes == 0 or self._current_bytes + length <= LOG_LIMIT_BYTES:
            return
        self._close_handle()
        try:
            os.replace(self.current_path, self.previous_path)
        except OSError as error:
            self._fail(f"cannot rotate {self.current_path}: {error}", error)
        self._current_bytes = 0
        self._handle = self._open()

    @contextlib.contextmanager
    def capture(self, execution_id: str) -> Iterator[None]:
        """Point fd 1/2 at this execution's pipes for the duration of the block."""
        out_read, out_write = os.pipe()
        err_read, err_write = os.pipe()
        saved_out = os.dup(1)
        saved_err = os.dup(2)
        readers = (
            threading.Thread(
                target=self._drain,
                args=(out_read, "stdout", execution_id),
                name="watt-code-capture-out",
                daemon=True,
            ),
            threading.Thread(
                target=self._drain,
                args=(err_read, "stderr", execution_id),
                name="watt-code-capture-err",
                daemon=True,
            ),
        )
        for reader in readers:
            reader.start()
        for stream in (sys.stdout, sys.stderr):
            stream.flush()
        os.dup2(out_write, 1)
        os.dup2(err_write, 2)
        try:
            yield
        finally:
            try:
                for stream in (sys.stdout, sys.stderr):
                    stream.flush()
            finally:
                os.dup2(saved_out, 1)
                os.dup2(saved_err, 2)
                for descriptor in (saved_out, saved_err, out_write, err_write):
                    os.close(descriptor)

    def _drain(self, read_fd: int, kind: str, execution_id: str) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            while True:
                data = os.read(read_fd, READ_BYTES)
                if not data:
                    break
                self._record_capture(kind, decoder.decode(data), execution_id)
            self._record_capture(kind, decoder.decode(b"", final=True), execution_id)
        finally:
            os.close(read_fd)

    def _record_capture(self, kind: str, text: str, execution_id: str) -> None:
        if not text:
            return
        try:
            self.write(kind, text, execution_id)
        except JournalError:
            pass  # the writer already reported the failure on the runtime's stderr

    def _close_handle(self) -> None:
        handle = getattr(self, "_handle", None)
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass

    def close(self) -> None:
        """Stop writing and release the alert descriptor."""
        with self._lock:
            self._close_handle()
            self._handle = None
            try:
                os.close(self._alert_fd)
            except OSError:
                pass
