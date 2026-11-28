"""AC-6 component boundary: the client bundle registers the panel and the composer dropdown."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
HELPER = Path(__file__).resolve().parent / "helpers" / "f15_unit.mjs"
PLUGIN = ROOT / "packages" / "dsh-plugin"


def run_scenario(name: str) -> dict:
    completed = subprocess.run(
        ["node", str(HELPER), name],
        env={**os.environ, "F15_PLUGIN_ROOT": str(PLUGIN)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"f15 unit helper {name} failed:\n{completed.stdout}\n{completed.stderr}"
        )
    return json.loads(completed.stdout.strip().splitlines()[-1])


@unittest.skipUnless(
    (PLUGIN / "dist" / "client.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class F15Ac6ClientUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run_scenario("client")

    def test_bundle_mounts_manage_and_the_selection_stream(self):
        self.assertIn("manage", self.result["descriptors"])
        self.assertIn("watchSelection", self.result["descriptors"])
        self.assertIn("watchJobs", self.result["descriptors"])
        self.assertEqual(self.result["id"], "watt-code-dsh-plugin")

    def test_panel_and_composer_dropdown_are_registered(self):
        names = [entry[1] for entry in self.result["calls"] if entry[0] == "register"]
        self.assertIn("sidebar.right.pane.tab", names)
        self.assertIn("conversation.input.left", names)
        # Creation lives in the panel only; no header action, no composer takeover.
        self.assertNotIn("conversation.session.header.actions", names)
        self.assertNotIn("conversation.composer", names)

    def test_tool_rows_are_registered_under_the_tool_names(self):
        # F3.5 AC-5: exactly the execute_code row plus the two conclusion rows.
        keys = sorted(
            entry[2]
            for entry in self.result["calls"]
            if entry[0] == "register" and entry[1] == "tool.call.toolview"
        )
        self.assertEqual(keys, ["complete", "execute_code", "give_up"])

    def test_conclusion_node_definition_and_view_are_registered(self):
        # F3.5 AC-5: one turn-level Definition on the chat target, and its node view.
        definitions = [
            entry[1:] for entry in self.result["calls"] if entry[0] == "definition"
        ]
        self.assertEqual(
            definitions,
            [
                ["watt-code-final", "chat"],
                ["watt-code-wait", "chat"],
                ["watt-code-swap", "chat"],
            ],
        )
        keys = [
            entry[2]
            for entry in self.result["calls"]
            if entry[0] == "register" and entry[1] == "conversation.chat.node"
        ]
        self.assertEqual(keys, ["watt-code-final", "watt-code-wait", "watt-code-swap"])
        self.assertIn("uiConversation", self.result["inject"])

    def test_ui_runs_in_a_child_that_injects_the_mounted_remote(self):
        self.assertTrue(self.result["uiInjectsMountedRemote"])

    def test_panel_is_reachable_from_the_sidebar_guide(self):
        self.assertTrue(self.result["tabHasGuide"])

    def test_dropdown_renders_in_every_session(self):
        self.assertTrue(self.result["inputRenders"])

    def test_no_restart_surface(self):
        self.assertNotIn("restart", self.result["descriptors"])
        self.assertNotIn("restart", json.dumps(self.result["calls"]))


if __name__ == "__main__":
    sys.exit(unittest.main())
