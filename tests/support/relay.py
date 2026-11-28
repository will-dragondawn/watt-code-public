"""The host's real service relay (packages/dsh-plugin/dist/service-relay.js) in a child process, for tests.

Since service-relay, the runtime's client (``mcp_http``) reaches a service only
through the relay: ``Relay({"reader": url})`` registers each service with a
fixed registration id and no headers (or the ones given), and ``address(name)``
is what ``mcp_http`` takes: a runtime's address, for a runtime bound to the
session given (``session``; None for an unbound one). Needs the built plugin
and node.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
REGISTRATION = "sr1_00000000-0000-4000-8000-000000000000"
RUNTIME = "rt1_00000000-0000-4000-8000-000000000000"

SCRIPT = r"""
const [dist, socketPath, raw] = process.argv.slice(1)
const { ServiceRelay } = await import(`${dist}/service-relay.js`)
const config = JSON.parse(raw)
const records = Object.fromEntries(Object.entries(config.services).map(([name, url]) => [name, {
  v: 3, kind: 'url', name, registrationId: config.registration, url, headers: (config.headers[name] ?? []).map(([header]) => ({ name: header })),
  addedAt: '2026-01-01T00:00:00.000Z', scan: null,
}]))
const relay = new ServiceRelay({
  service: name => records[name],
  headerValues: async record => Object.fromEntries((config.headers[record.name] ?? []).map(([header, value]) => [header.toLowerCase(), value])),
  sessionOf: runtimeId => (runtimeId === config.runtime && config.session !== null ? config.session : undefined),
  hostOffer: () => undefined,
}, socketPath)
await relay.start()
console.log(socketPath)
process.stdin.resume()
process.stdin.on('end', async () => { await relay.close(); process.exit(0) })
"""


class Relay:
    def __init__(self, services: dict[str, str], headers: dict[str, list[tuple[str, str]]] | None = None, session: str | None = None) -> None:  # fmt: skip
        self.directory = tempfile.TemporaryDirectory(prefix="relay-")
        socket_path = str(Path(self.directory.name) / "relay.sock")
        config = {"services": services, "headers": headers or {}, "registration": REGISTRATION, "runtime": RUNTIME, "session": session}  # fmt: skip
        self.process = subprocess.Popen(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                DIST.as_uri(),
                socket_path,
                json.dumps(config),
            ],  # fmt: skip
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        line = self.process.stdout.readline().strip()
        if line != socket_path:
            self.process.kill()
            raise RuntimeError(f"the relay did not start: {self.process.stderr.read()}")
        self.socket_path = socket_path

    def address(self, name: str) -> tuple[str, str, str, str]:
        return (self.socket_path, RUNTIME, name, REGISTRATION)

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.stdin.close()
            self.process.wait(timeout=10)
        self.process.stdout.close()
        self.process.stderr.close()
        self.directory.cleanup()
