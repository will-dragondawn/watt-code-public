"""runtime-permissions AC-2 (R3, R4, R5, R6, R6a): mismatch in list, admission order, fixed texts."""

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


WS_TEXT = (
    "Not executed: the session's permission changed after this runtime was started. "
    "The user must create and select a new runtime, or switch the permission to workspace-write."
)
PERMISSION_LINE = (
    "Permission changed to danger-full-access; this runtime runs under workspace-write. "
    "Create a new runtime, or switch the permission to workspace-write."
)


@unittest.skipUnless(BUILT, "plugin artifacts are missing; run scripts/build.py")
class RuntimePermissionsAdmission(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("admission")
        cls.t = run("texts")

    def test_only_an_in_use_runtime_of_a_live_session_with_another_mode_is_marked(self):
        listed = self.r["list"]
        self.assertEqual(listed["inUse"]["permissionChanged"], "danger-full-access")
        for name in ("fresh", "dead", "notLive", "same"):
            self.assertIsNone(listed[name]["permissionChanged"], name)
        self.assertEqual(listed["same"]["sandbox"], "danger-full-access")

    def test_admission_order_is_no_selection_dead_permission_busy(self):
        self.assertEqual(self.r["noSelection"], {"kind": "no_selection"})
        self.assertEqual(self.r["deadFirst"], {"kind": "dead_not_executed"})
        self.assertEqual(
            self.r["permissionBeforeBusy"],
            {"kind": "permission_changed", "sandbox": "workspace-write"},
        )

    def test_switching_back_clears_the_mismatch(self):
        self.assertEqual(self.r["backToBusy"], {"kind": "busy"})
        self.assertIsNone(self.r["listAfterSwitchBack"])

    def test_the_model_sees_the_fixed_text(self):
        self.assertEqual(self.t["workspace"], WS_TEXT)
        self.assertEqual(
            self.t["full"], WS_TEXT.replace("workspace-write.", "danger-full-access.")
        )
        self.assertNotIn("read-only", self.t["unknownSandbox"])

    def test_composer_shows_the_permission_line_above_the_services_line_and_locks(self):
        self.assertEqual(
            self.t["both"],
            [
                ["permission", PERMISSION_LINE + " Sending is locked."],
                ["stale", "Services changed; stop this runtime and create a new one to use them: svc"],
            ],
        )
        self.assertEqual(
            self.t["permissionOnly"],
            [["permission", PERMISSION_LINE + " Sending is locked."]],
        )
        self.assertEqual(self.t["none"], [])
        self.assertEqual(
            self.t["unselected"][0],
            ["locked", "No runtime selected; sending is locked"],
        )


if __name__ == "__main__":
    unittest.main()
