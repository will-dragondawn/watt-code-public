"""runtime-permissions AC-6 (R2): registry v6, runtime records v5 with sandbox."""

import json
import os
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
HELPER = Path(__file__).resolve().parent / "helpers" / "rp_unit.mjs"
PLUGIN = ROOT / "packages" / "dsh-plugin"
BUILT = (PLUGIN / "dist" / "runtime-manager.js").is_file()


def run(name: str) -> dict:
    completed = subprocess.run(
        ["node", str(HELPER), name],
        env={**os.environ, "RP_PLUGIN_ROOT": str(PLUGIN)},
        capture_output=True,
        text=True,
        timeout=120,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"rp unit helper {name} failed:\n{completed.stdout}\n{completed.stderr}"
        )
    return json.loads(completed.stdout.strip().splitlines()[-1])


@unittest.skipUnless(BUILT, "plugin artifacts are missing; run scripts/build.py")
class RuntimePermissionsRegistry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("registry")

    def test_a_v5_registry_is_read_as_v6_with_workspace_write_runtimes(self):
        registry = self.r["fromV5"]["ok"]
        record = next(iter(registry["runtimes"].values()))
        self.assertEqual(
            (registry["v"], record["v"], record["sandbox"]), (9, 5, "workspace-write")
        )
        self.assertEqual(self.r["empty"], 9)

    def test_a_v6_runtime_keeps_its_sandbox(self):
        record = next(iter(self.r["v6Full"]["ok"]["runtimes"].values()))
        self.assertEqual(record["sandbox"], "danger-full-access")

    def test_unknown_missing_or_misplaced_sandbox_values_are_refused(self):
        self.assertEqual(
            self.r["v6ReadOnly"], {"error": "runtime record sandbox is unknown"}
        )
        self.assertEqual(
            self.r["v6Unknown"], {"error": "runtime record sandbox is unknown"}
        )
        self.assertEqual(
            self.r["v6Missing"], {"error": 'runtime record is missing field "sandbox"'}
        )
        self.assertEqual(
            self.r["v6OldRecord"],
            {"error": 'runtime record is missing field "sandbox"'},
        )
        self.assertEqual(
            self.r["v5WithSandbox"],
            {"error": 'runtime record has unknown field "sandbox"'},
        )
        self.assertEqual(self.r["v7"], {"error": 'registry is missing field "sessionServices"'})


if __name__ == "__main__":
    unittest.main()
