"""The end signal of one attempt (R12): a local URL the agent curls with complete or give_up."""

from __future__ import annotations

import http.server
import secrets
import threading
import time

OUTCOMES = ("complete", "give_up")


def now_ms() -> int:
    return int(time.time() * 1000)


class Hook:
    """Listens on 127.0.0.1; the first valid call ends the attempt, later ones are only recorded."""

    def __init__(self) -> None:
        self.token = secrets.token_urlsafe(16)
        self.calls: list[dict] = []
        self.first: dict | None = None
        self._ended = threading.Event()
        hook = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("content-length") or 0)
                body = (
                    self.rfile.read(min(length, 1024))
                    .decode("utf-8", "replace")
                    .strip()
                )
                if self.path != f"/a/{hook.token}":
                    self.send_response(404)
                    self.end_headers()
                    return
                call = {"at": now_ms(), "outcome": body}
                hook.calls.append(call)
                if body in OUTCOMES and hook.first is None:
                    hook.first = call
                    hook._ended.set()
                self.send_response(204 if body in OUTCOMES else 400)
                self.end_headers()

            def log_message(self, *_args: object) -> None:
                pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}/a/{self.token}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def wait_first(self, deadline_ms: int) -> dict | None:
        """The first valid call, or None when the wall-clock deadline passes first."""
        self._ended.wait(max(0.0, (deadline_ms - now_ms()) / 1000))
        return self.first

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
