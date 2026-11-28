"""Start the service: ``python -m semantic_service [--dir DIR] [--port 8932]``.

It listens on 127.0.0.1 only and prints its address as the one line of stdout.
"""

from __future__ import annotations

import argparse
import socket
import sys
from pathlib import Path

import uvicorn

from . import server, settings
from .reading.model import build_client, build_route


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m semantic_service")
    parser.add_argument("--dir", type=Path, default=settings.DEFAULT_DIRECTORY)
    parser.add_argument("--port", type=int, default=8932)
    args = parser.parse_args()
    try:
        loaded = settings.load(args.dir.expanduser())
    except settings.SettingsError as error:
        print(f"semantic_service: {error}", file=sys.stderr)
        return 2
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind(("127.0.0.1", args.port))
    except OSError as error:
        print(
            f"semantic_service: cannot listen on 127.0.0.1:{args.port}: {error.strerror}",
            file=sys.stderr,
        )
        return 1
    client = build_client(
        build_route(loaded.reading), timeout_ms=loaded.reading.timeout_ms
    )
    print(f"http://127.0.0.1:{listener.getsockname()[1]}/mcp", flush=True)
    try:
        uvicorn.Server(
            uvicorn.Config(server.build(loaded, client), log_level="warning")
        ).run(sockets=[listener])
    except KeyboardInterrupt:
        pass  # Ctrl-C is how the user stops it; no traceback for that
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
