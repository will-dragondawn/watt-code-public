"""runtime-permissions AC-1, AC-6 (R1, R2, R9): create reads the session's mode."""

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
class RuntimePermissionsCreate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("create")

    def test_workspace_write_is_confined_and_recorded(self):
        self.assertEqual(
            self.r["workspaceWrite"],
            {"confined": 1, "mode": "workspace-write", "sandbox": "workspace-write"},
        )

    def test_danger_full_access_spawns_the_runtime_without_confine(self):
        full = self.r["fullAccess"]
        self.assertEqual(
            (full["confined"], full["spawned"], full["sandbox"]),
            (0, True, "danger-full-access"),
        )

    def test_the_scan_process_keeps_its_rule(self):
        self.assertEqual(self.r["scan"], {"mode": "workspace-write", "extra": []})

    def test_read_only_is_refused_with_the_fixed_text_and_writes_no_record(self):
        self.assertEqual(
            self.r["readOnly"],
            {
                "error": "BAD_REQUEST: the session's permission is read-only; a runtime cannot start under it",
                "runtimes": 0,
                "confined": 0,
            },
        )

    def test_a_session_not_live_in_the_host_is_refused(self):
        self.assertEqual(
            self.r["unknown"],
            {"error": "BAD_REQUEST: unknown session", "runtimes": 0, "confined": 0},
        )


if __name__ == "__main__":
    unittest.main()
