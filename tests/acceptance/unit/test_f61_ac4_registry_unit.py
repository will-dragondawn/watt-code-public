"""F6.1 AC-4/AC-5/AC-6 unit: the registry (v4 since service-relay, v5 since host-services), the stale computation, registration rules and the new frames (host side)."""

import json
import re
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
RUNTIME = "rt1_12345678-1234-4123-8123-123456789abc"
A, B, C = "a" * 64, "b" * 64, "c" * 64
R1 = "sr1_11111111-1111-4111-8111-111111111111"
R2 = "sr1_22222222-2222-4222-8222-222222222222"

SCRIPT = r"""
const [path, runtimeId, A, B, C, R1, R2] = process.argv.slice(1)
const p = await import(path)
const m = await import(path.replace('runtime-protocol.js', 'runtime-manager.js'))
const attempt = fn => { try { return { ok: fn() } } catch (error) { return { error: error.message } } }
const at = '2026-01-01T00:00:00.000Z'
const ok = digest => ({ at, ok: true, digest, functions: 2, title: null, version: null })
const service = (name, url, scan, registrationId = R1) => ({ v: 3, kind: 'url', name, registrationId, url, headers: [], addedAt: at, scan })
// The v4 registry's service record (v2), before host-services added kind.
const serviceV2 = (name, url, scan, registrationId = R1) => ({ v: 2, name, registrationId, url, headers: [], addedAt: at, scan })
const runtime = (state, services) => ({ v: 4, id: runtimeId, cwd: '/w', createdAt: at, state, process: null, services })
const bound = { reader: { registrationId: R1, digest: A } }
const same = { reader: service('reader', 'http://h/mcp', ok(A)) }
const v2 = {
  v: 2,
  runtimes: { [runtimeId]: { v: 2, id: runtimeId, cwd: '/w', createdAt: at, state: 'in-use', process: null } },
  bindings: { s1: { v: 2, sessionId: 's1', runtimeId, pending: [] } },
}
const v5 = { v: 5, runtimes: { [runtimeId]: runtime('in-use', bound) }, bindings: v2.bindings, services: same }
const v4 = { ...v5, v: 4, services: { reader: serviceV2('reader', 'http://h/mcp', ok(A)) } }
const v3 = {
  v: 3,
  runtimes: { [runtimeId]: { ...runtime('in-use', { reader: { url: 'http://h/mcp', digest: A } }), v: 3 } },
  bindings: v2.bindings,
  services: { reader: { v: 1, name: 'reader', url: 'http://h/mcp', addedAt: at, scan: ok(A) } },
}
const stale = (state, services, registered) => p.staleServices(runtime(state, services), registered)
console.log(JSON.stringify({
  fromV2: attempt(() => p.parseRegistry(v2)),
  fromV3: attempt(() => p.parseRegistry(v3)),
  v4: attempt(() => p.parseRegistry(v4)),
  v5: attempt(() => p.parseRegistry(v5)),
  v1: attempt(() => p.parseRegistry({ ...v2, v: 1 })),
  v6: attempt(() => p.parseRegistry({ ...v5, v: 6 })),
  v2RecordInV5: attempt(() => p.parseRegistry({ ...v5, runtimes: v2.runtimes })),
  v3RecordInV5: attempt(() => p.parseRegistry({ ...v5, runtimes: v3.runtimes })),
  v1ServiceInV5: attempt(() => p.parseRegistry({ ...v5, services: v3.services })),
  v2ServiceInV5: attempt(() => p.parseRegistry({ ...v5, services: v4.services })),
  v3ServiceInV4: attempt(() => p.parseRegistry({ ...v4, services: same })),
  v5WithoutServices: attempt(() => p.parseRegistry({ v: 5, runtimes: {}, bindings: {} })),
  serviceExtraField: attempt(() => p.parseRegistry({ ...v5, services: { reader: { ...same.reader, token: 'x' } } })),
  headerWithValue: attempt(() => p.parseRegistry({ ...v5, services: { reader: { ...same.reader, headers: [{ name: 'Authorization', value: 'x' }] } } })),
  serviceKeyMismatch: attempt(() => p.parseRegistry({ ...v5, services: { other: same.reader } })),
  empty: p.emptyRegistry(),
  stale: {
    same: stale('in-use', bound, same),
    failedScanKeepsLastDigest: stale('in-use', bound, { reader: service('reader', 'http://h/mcp', { at, ok: false, error: 'down', digest: A }) }),
    digest: stale('new', bound, { reader: service('reader', 'http://h/mcp', ok(B)) }),
    digestBehindAFailedScan: stale('in-use', bound, { reader: service('reader', 'http://h/mcp', { at, ok: false, error: 'down', digest: B }) }),
    reregistered: stale('in-use', bound, { reader: service('reader', 'http://h/mcp', ok(A), R2) }),
    removed: stale('in-use', bound, {}),
    added: stale('in-use', bound, { ...same, zeta: service('zeta', 'http://z/mcp', ok(C)), alpha: service('alpha', 'http://a/mcp', ok(C)) }),
    addedButFailing: stale('in-use', bound, { ...same, broken: service('broken', 'http://b/mcp', { at, ok: false, error: 'down', digest: null }), fresh: service('fresh', 'http://f/mcp', null) }),
    dead: stale('dead', bound, {}),
  },
  problems: Object.fromEntries([
    ['reader', 'http://127.0.0.1:1/mcp'], ['r2_d2', 'https://h/mcp'], ['Reader', 'http://h'], ['_x', 'http://h'], ['9a', 'http://h'],
    ['a-b', 'http://h'], ['class', 'http://h'], ['await', 'http://h'], ['help', 'http://h'], ['x', 'ftp://h'], ['x', 'h/mcp'], ['x', ''],
  ].map(([name, url]) => [`${name} ${url}`, p.serviceProblem(name, url)])),
  staleEvent: attempt(() => p.parseEventFrame({ v: 7, requestId: null, runtimeId, type: 'service_stale', service: 'reader' }, runtimeId)),
  staleEventV2: attempt(() => p.parseEventFrame({ v: 2, requestId: null, runtimeId, type: 'service_stale', service: 'reader' }, runtimeId)),
  staleEventExtra: attempt(() => p.parseEventFrame({ v: 7, requestId: null, runtimeId, type: 'service_stale', service: 'reader', url: 'x' }, runtimeId)),
  responseV2: attempt(() => p.parseResponseFrame({ v: 2, requestId: 'r', runtimeId, type: 'ok' }, 'r', runtimeId)),
  requests: {
    list: attempt(() => p.parseManagementRequest({ v: 2, method: 'listServices' })),
    scan: attempt(() => p.parseManagementRequest({ v: 2, method: 'scanServices' })),
    add: attempt(() => p.parseManagementRequest({ v: 2, method: 'addService', defaultOn: true, name: 'reader', url: 'http://h/mcp', headers: [] })),
    remove: attempt(() => p.parseManagementRequest({ v: 2, method: 'removeService', name: 'reader' })),
    addExtra: attempt(() => p.parseManagementRequest({ v: 2, method: 'addService', defaultOn: true, name: 'reader', url: 'http://h/mcp', headers: [], token: 'x' })),
    edit: attempt(() => p.parseManagementRequest({ v: 2, method: 'editService', name: 'reader', url: 'http://h/mcp' })),
  },
  serviceReply: attempt(() => p.parseManagementReply({ v: 2, ok: true, value: { services: Object.values(same).map(row => ({ ...row, v: 6, defaultOn: true, instructions: null, sectionDefaults: {} })), offers: [] } })),
  listingWithValue: attempt(() => p.parseManagementReply({ v: 2, ok: true, value: { services: [{ ...same.reader, v: 6, defaultOn: true, instructions: null, sectionDefaults: {}, headers: [{ name: 'Authorization', set: true, value: 'x' }] }], offers: [] } })),
  generatorVersion: m.SERVICE_GENERATOR_VERSION,
  protocolVersion: p.RUNTIME_PROTOCOL_VERSION,
}))
"""


@unittest.skipUnless(
    (DIST / "runtime-protocol.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class F61RegistryUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                (DIST / "runtime-protocol.js").as_uri(),
                RUNTIME,
                A,
                B,
                C,
                R1,
                R2,
            ],  # fmt: skip
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        cls.r = json.loads(completed.stdout)

    def test_a_v2_registry_is_read_as_v5_with_no_services(self):
        registry = self.r["fromV2"]["ok"]
        # runtime-permissions R2: registries are now read as v6, runtime records as v5.
        self.assertEqual((registry["v"], registry["services"]), (9, {}))
        record = registry["runtimes"][RUNTIME]
        self.assertEqual(
            (record["v"], record["services"], record["sandbox"]),
            (5, {}, "workspace-write"),
        )
        self.assertEqual((record["state"], record["cwd"]), ("in-use", "/w"))
        self.assertEqual(registry["bindings"]["s1"]["runtimeId"], RUNTIME)

    def test_a_v3_registry_is_read_as_v5(self):
        # service-relay: services get a fresh registrationId and no headers;
        # a runtime bound by address keeps no binding (its runtime is unreachable).
        # host-services: they are URL services.
        registry = self.r["fromV3"]["ok"]
        service = registry["services"]["reader"]
        self.assertEqual(
            (service["v"], service["kind"], service["url"], service["headers"]),
            (6, "url", "http://h/mcp", []),
        )
        self.assertRegex(service["registrationId"], r"^sr1_[0-9a-f-]{36}$")
        self.assertEqual(service["scan"]["digest"], A)
        self.assertEqual(registry["runtimes"][RUNTIME]["services"], {})

    def test_v4_and_v5_are_read_and_other_versions_are_refused(self):
        self.assertEqual(self.r["v4"]["ok"], self.r["v5"]["ok"])
        registry = self.r["v5"]["ok"]
        self.assertEqual(registry["v"], 9)  # service-instructions-prompt R14
        self.assertEqual(
            registry["runtimes"][RUNTIME]["services"],
            {"reader": {"registrationId": R1, "digest": A}},
        )
        self.assertEqual(registry["services"]["reader"]["registrationId"], R1)
        self.assertEqual(registry["services"]["reader"]["scan"]["digest"], A)
        self.assertEqual(
            self.r["empty"], {"v": 9, "runtimes": {}, "bindings": {}, "services": {}, "sessionServices": {}}
        )
        for name in ("v1", "v6", "v2RecordInV5", "v3RecordInV5", "v1ServiceInV5", "v2ServiceInV5", "v3ServiceInV4", "v5WithoutServices", "serviceKeyMismatch"):  # fmt: skip
            self.assertIn("error", self.r[name], name)

    def test_invariant_2_a_service_record_has_no_room_for_a_credential(self):
        self.assertEqual(
            self.r["serviceExtraField"]["error"],
            'service record has unknown field "token"',
        )
        self.assertIn("error", self.r["requests"]["addExtra"])
        # service-relay: a header carries its name only, in the registry and in the panel's listing.
        self.assertIn("error", self.r["headerWithValue"])
        self.assertIn("error", self.r["listingWithValue"])

    def test_stale_is_computed_from_registration_digest_and_membership(self):
        stale = self.r["stale"]
        self.assertEqual(stale["same"], [])
        self.assertEqual(stale["failedScanKeepsLastDigest"], [])
        self.assertEqual(stale["digest"], ["reader"])
        self.assertEqual(stale["digestBehindAFailedScan"], ["reader"])
        # service-relay: a new registration under the same name and address is a change.
        self.assertEqual(stale["reregistered"], ["reader"])
        self.assertEqual(stale["removed"], ["reader"])
        self.assertEqual(stale["added"], ["alpha", "zeta"])
        # Only a service that scans counts as added.
        self.assertEqual(stale["addedButFailing"], [])
        self.assertEqual(stale["dead"], [])

    def test_registration_rules(self):
        problems = self.r["problems"]
        self.assertIsNone(problems["reader http://127.0.0.1:1/mcp"])
        self.assertIsNone(problems["r2_d2 https://h/mcp"])
        for key in ("Reader http://h", "_x http://h", "9a http://h", "a-b http://h"):
            self.assertIn("starts with a lowercase letter", problems[key], key)
        for key in ("class http://h", "await http://h"):
            self.assertIn("Python keyword", problems[key], key)
        self.assertIn("svc.help", problems["help http://h"])
        self.assertIn("http:// or https://", problems["x ftp://h"])
        for key in ("x h/mcp", "x "):
            self.assertIn("not a URL", problems[key], key)

    def test_the_keyword_list_is_pythons(self):
        import keyword

        source = (ROOT / "packages" / "dsh-plugin" / "src" / "runtime-protocol.ts").read_text()  # fmt: skip
        block = re.search(r"PYTHON_KEYWORDS = new Set\(\[(.*?)\]\)", source, re.S).group(1)  # fmt: skip
        listed = set(re.findall(r"'(\w+)'", block))
        # Names that start with a capital are already refused by the first rule.
        self.assertEqual(listed, {word for word in keyword.kwlist if word[0].islower()})

    def test_the_service_stale_event(self):
        # The event came with protocol v3; service-background-calls moved the protocol to v4, service-relay to v5, image-context to v6.
        self.assertEqual(self.r["protocolVersion"], 7)
        self.assertEqual(
            self.r["staleEvent"]["ok"],
            {
                "v": 7,
                "requestId": None,
                "runtimeId": RUNTIME,
                "type": "service_stale",
                "service": "reader",
            },  # fmt: skip
        )
        for name in ("staleEventV2", "staleEventExtra", "responseV2"):
            self.assertIn("error", self.r[name], name)

    def test_the_four_operations(self):
        requests = self.r["requests"]
        self.assertEqual(requests["list"]["ok"], {"v": 2, "method": "listServices"})
        self.assertEqual(requests["scan"]["ok"], {"v": 2, "method": "scanServices"})
        self.assertEqual(requests["add"]["ok"]["name"], "reader")
        self.assertEqual(requests["remove"]["ok"]["name"], "reader")
        # There is no edit.
        self.assertIn("error", requests["edit"])
        self.assertEqual(
            self.r["serviceReply"]["ok"]["value"]["services"][0]["name"], "reader"
        )

    def test_both_sides_name_the_same_generated_directory(self):
        scan = (ROOT / "packages" / "runtime" / "watt_code_runtime" / "service_scan.py").read_text()  # fmt: skip
        version = int(re.search(r"^GENERATOR_VERSION = (\d+)$", scan, re.M).group(1))
        self.assertEqual(self.r["generatorVersion"], version)


if __name__ == "__main__":
    unittest.main()
