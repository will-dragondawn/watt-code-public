"""F6.2 AC-4 unit: the formats F6.1 wrote are still read (service-relay moved the registry to v4 and reads v3 forward)."""

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
RUNTIME_SOURCE = ROOT / "packages" / "runtime" / "watt_code_runtime"
sys.path.insert(0, str(RUNTIME_SOURCE))

import contract  # noqa: E402
import service_client  # noqa: E402
import service_scan  # noqa: E402

RUNTIME = "rt1_12345678-1234-4123-8123-123456789abc"
AT = "2026-11-19T19:00:00.000Z"
A, B = "a" * 64, "b" * 64
# A registry as the F6.1 host wrote it: a scanned service, one whose scan failed
# after an earlier success, one that never scanned, and a runtime bound to the first.
F61_REGISTRY = {
    "v": 3,
    "runtimes": {
        RUNTIME: {
            "v": 3,
            "id": RUNTIME,
            "cwd": "/w",
            "createdAt": AT,
            "state": "in-use",
            "process": None,
            "services": {"reader": {"url": "http://127.0.0.1:8931/mcp", "digest": A}},
        }
    },
    "bindings": {
        "s1": {"v": 2, "sessionId": "s1", "runtimeId": RUNTIME, "pending": []}
    },  # fmt: skip
    "services": {
        "reader": {
            "v": 1,
            "name": "reader",
            "url": "http://127.0.0.1:8931/mcp",
            "addedAt": AT,
            "scan": {
                "at": AT,
                "ok": True,
                "digest": A,
                "functions": 4,
                "title": "Mock Service",
                "version": "0.3.1",
            },
        },  # fmt: skip
        "down": {
            "v": 1,
            "name": "down",
            "url": "http://127.0.0.1:1/mcp",
            "addedAt": AT,
            "scan": {
                "at": AT,
                "ok": False,
                "error": "cannot read the service: All connection attempts failed",
                "digest": B,
            },
        },  # fmt: skip
        "never": {
            "v": 1,
            "name": "never",
            "url": "http://127.0.0.1:2/mcp",
            "addedAt": AT,
            "scan": {
                "at": AT,
                "ok": False,
                "error": "cannot read the service: All connection attempts failed",
                "digest": None,
            },
        },  # fmt: skip
    },
}
F61_MANIFEST = {"v": 1, "services": [{"name": "reader", "url": "http://127.0.0.1:8931/mcp", "digest": A, "path": f"/s/reader/{A}-g1"}]}  # fmt: skip
# service-relay: manifest v2 has no address, only the relay and the registration.
RELAY_MANIFEST = {"v": 2, "runtimeId": "rt1_12345678-1234-4123-8123-123456789abc", "services": [{"name": "reader", "registrationId": "sr1_11111111-1111-4111-8111-111111111111", "relay": "/opt/wc/relay-000000000000.sock", "digest": A, "path": f"/s/reader/{A}-g1"}]}  # fmt: skip

SCRIPT = r"""
const [path, registry] = process.argv.slice(1)
const p = await import(path)
const m = await import(path.replace('runtime-protocol.js', 'runtime-manager.js'))
const parsed = p.parseRegistry(JSON.parse(registry))
console.log(JSON.stringify({
  parsed,
  stale: p.staleServices(Object.values(parsed.runtimes)[0], parsed.services),
  protocolVersion: p.RUNTIME_PROTOCOL_VERSION,
  generatorVersion: m.SERVICE_GENERATOR_VERSION,
}))
"""


class F62Ac4Formats(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        done = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                str(DIST / "runtime-protocol.js"),
                json.dumps(F61_REGISTRY),
            ],  # fmt: skip
            capture_output=True,
            text=True,
        )
        if done.returncode != 0:
            raise AssertionError(done.stderr)
        cls.r = json.loads(done.stdout)

    def test_a_registry_written_by_f61_is_read_forward(self):
        # service-relay: v3 is read as v4; every service keeps its address and
        # scan, gains a registrationId and no headers. host-services: read as v5, URL services.
        parsed = self.r["parsed"]
        self.assertEqual(parsed["v"], 9)  # service-instructions-prompt R14
        self.assertEqual(parsed["bindings"], F61_REGISTRY["bindings"])
        for name, old in F61_REGISTRY["services"].items():
            new = parsed["services"][name]
            self.assertEqual({key: new[key] for key in ("name", "url", "addedAt", "scan")}, {key: old[key] for key in ("name", "url", "addedAt", "scan")})  # fmt: skip
            self.assertEqual((new["v"], new["kind"], new["headers"]), (6, "url", []))
            self.assertRegex(new["registrationId"], r"^sr1_")
        runtime = parsed["runtimes"][RUNTIME]
        self.assertEqual(
            (runtime["v"], runtime["state"], runtime["services"]), (5, "in-use", {})
        )

    def test_its_runtime_is_marked_only_for_services_that_scan(self):
        # The F6.1 runtime was bound by address, which no v4 registration matches:
        # "reader" scans and is new to it; "down" and "never" have no successful scan.
        self.assertEqual(self.r["stale"], ["reader"])

    def test_no_version_moved(self):
        # F6.2 left the control protocol at 3; service-background-calls moved it to 4, service-relay to 5, image-context to 6.
        server = (RUNTIME_SOURCE / "server.py").read_text(encoding="utf-8")
        self.assertEqual(re.search(r"^PROTOCOL_VERSION = (\d+)$", server, re.M).group(1), "7")  # fmt: skip
        self.assertEqual(self.r["protocolVersion"], 7)
        self.assertEqual((self.r["generatorVersion"], service_scan.GENERATOR_VERSION), (1, 1))  # fmt: skip
        self.assertEqual(service_client.MANIFEST_VERSION, 2)
        self.assertEqual(contract.CATALOG_VERSION, 1)

    def write(self, directory, manifest):
        import os

        path = os.path.join(directory, "manifest.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle)
        return path

    def test_a_manifest_written_by_f61_is_refused(self):
        # Its runtime speaks an older control protocol and is unreachable; its
        # manifest names an address the runtime may no longer use (service-relay R4).
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "unsupported version"):
                service_client.bind_svc(
                    self.write(directory, F61_MANIFEST), lambda service: None
                )
            sys.modules.pop("svc", None)

    def test_a_relay_manifest_is_bound(self):
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            try:
                svc = service_client.bind_svc(
                    self.write(directory, RELAY_MANIFEST), lambda service: None
                )
                # The generated directory is not there, so the service is skipped, not refused.
                self.assertEqual(svc.help(), "No services are registered.")
                self.assertEqual(len(service_client.skipped), 1)
            finally:
                sys.modules.pop("svc", None)
                service_client.skipped.clear()


if __name__ == "__main__":
    unittest.main()
