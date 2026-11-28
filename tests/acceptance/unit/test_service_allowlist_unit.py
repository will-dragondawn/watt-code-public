"""Allowlist registry migration, strict parsing and registration identity."""

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402

PARALLEL = True
ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages/dsh-plugin/dist"


class ServiceAllowlistUnit(unittest.TestCase):
    def test_queued_cancellation_only_updates_the_bound_sessions_snapshot(self):
        instance = f2_shell.server(str(ROOT))
        connection = Mock()
        execution = f2_shell.EXECUTION_ID
        with patch.object(f2_shell.service_client, "set_allowed") as install:
            def cancelled(session):
                instance._interrupt_requested = execution
                instance._handle_job(connection, {
                    "executionId": execution, "requestId": "fixture",
                    "sessionId": session, "services": [],
                })
                response = json.loads(connection.send.call_args.args[0])
                return response["result"]["outcome"]["kind"]

            self.assertEqual(cancelled("first"), "interrupted")
            self.assertIsNone(instance._session_id)
            install.assert_not_called()
            instance._bind_session("a")
            self.assertEqual(cancelled("b"), "internal_error")
            install.assert_not_called()
            self.assertEqual(cancelled("a"), "interrupted")
            install.assert_called_once_with([])

    def test_migration_effective_services_and_error_parity(self):
        client = (ROOT / "packages/runtime/watt_code_runtime/service_client.py").read_text()
        text = re.search(r"^NOT_REGISTERED = '([^']+)'", client, re.M)[1]
        subprocess.run(
            ["node", "--input-type=module", "-e", r"""
import assert from 'node:assert/strict'
const [dist, text] = process.argv.slice(1)
const p = await import(dist + '/runtime-protocol.js')
const { RELAY_MESSAGES } = await import(dist + '/service-relay.js')
const at = '2026-01-01T00:00:00.000Z'
const id = n => `sr1_${String(n).repeat(8)}-${String(n).repeat(4)}-4${String(n).repeat(3)}-8${String(n).repeat(3)}-${String(n).repeat(12)}`
const registrationId = id(1)
const runtimeId = 'rt1_12345678-1234-4123-8123-123456789abc'
const runtime = { v: 5, id: runtimeId, cwd: '/w', createdAt: at, state: 'in-use', process: null, sandbox: 'workspace-write', services: { alpha: { registrationId, digest: 'a'.repeat(64) } } }
const bindings = { s: { v: 2, sessionId: 's', runtimeId, pending: [] } }
const legacy = { v: 6, runtimes: { [runtimeId]: runtime }, bindings, services: { alpha: { v: 3, kind: 'host', name: 'alpha', registrationId, addedAt: at, scan: null } } }
const result = p.parseRegistry(legacy)
assert.equal(result.v, 9)
assert.deepEqual(result.bindings, bindings)
assert.equal(result.services.alpha.defaultOn, true)
assert.equal(Object.keys(result.sessionServices).length, 0)
assert.deepEqual(p.parseRegistry(JSON.parse(JSON.stringify(result))), result)
assert.throws(() => p.parseRegistry({ ...result, v: 10 }))
assert.throws(() => p.parseRegistry({ ...result, extra: true }))
assert.throws(() => p.parseRegistry({ ...result, sessionServices: { s: { [registrationId]: 'false' } } }))
for (const defaultOn of [true, false]) {
  const services = { alpha: { ...result.services.alpha, defaultOn } }
  for (const on of [undefined, true, false]) {
    const chosen = on === undefined ? undefined : { [registrationId]: on }
    assert.deepEqual(p.allowedServices(runtime, chosen, services), (on ?? defaultOn) ? ['alpha'] : [])
    assert.deepEqual(p.allowedServices(runtime, chosen, { alpha: { ...services.alpha, registrationId: id(2) } }), [])
  }
}
assert.throws(() => p.parseResponseFrame({v:6,requestId:'r',runtimeId,type:'ok'}, 'r', runtimeId), /unsupported version/)
assert.equal(RELAY_MESSAGES.notRegistered('beta'), text.replace('{service}', 'beta'))
""", str(DIST), text],
            check=True,
        )
