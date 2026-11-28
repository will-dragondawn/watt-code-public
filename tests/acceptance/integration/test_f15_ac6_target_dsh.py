"""AC-6: create/select separation, real /opt/wc socket, and management boundaries."""

import os
import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F15Ac6TargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = f15_env.run_scenario("ac6-boundary")

    def test_create_does_not_bind_and_uses_the_real_socket_directory(self):
        self.assertEqual(self.result["beforeSelect"], {"state": "new"})
        self.assertTrue(self.result["socketExists"])

    def test_management_rejections_are_specific(self):
        self.assertEqual(self.result["cwdCode"], "CWD_MISMATCH")
        self.assertEqual(self.result["boundCode"], "BOUND")
        self.assertEqual(self.result["staleCode"], "SELECTION_CHANGED")
        self.assertEqual(self.result["confirmCode"], "CONFIRM_REQUIRED")
        self.assertEqual(self.result["deadCode"], "NOT_NEW")

    def test_switch_marks_the_old_instance_dead(self):
        states = {entry["id"]: entry["state"] for entry in self.result["afterSwitch"]}
        self.assertIn("dead", states.values())
        self.assertIn("in-use", states.values())

    def test_credentials_do_not_reach_the_runtime(self):
        self.assertIn("absent", self.result["tool"])
        self.assertNotIn("f15-fake-credential-marker", self.result["tool"])

    def test_storage_and_sandbox_are_assembled(self):
        self.assertEqual(
            self.result["storage"], {"domain": "object", "sandbox": "object"}
        )


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
@unittest.skipUnless(
    os.environ.get("F15_FORMAL_CONFINEMENT") == "1",
    "owner-run formal confinement check",
)
class F15Ac6Confinement(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = f15_env.run_scenario("ac6-confine")

    def test_allowed_roots_are_writable_and_the_unrelated_directory_is_not(self):
        self.assertEqual(self.result["enforcement"], "full")
        self.assertTrue(self.result["workspaceWrote"])
        self.assertTrue(self.result["runtimeWrote"])
        self.assertTrue(self.result["optWrote"])
        self.assertFalse(self.result["sentinelWrote"])
        self.assertTrue(self.result["readOk"])


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F15Ac6Protocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = f15_env.run_scenario("ac6-protocol")

    def test_large_code_runs_without_a_total_frame_limit(self):
        self.assertEqual(self.result["hugeResult"]["outcome"], {"kind": "ok"})
        self.assertIn("huge", self.result["hugeResult"]["outputs"][0]["text"])
        entries = {entry["id"]: entry for entry in self.result["afterHuge"]}
        self.assertEqual(entries[self.result["afterHuge"][0]["id"]]["state"], "in-use")
        entries = {entry["id"]: entry for entry in self.result["afterHuge"]}
        self.assertEqual(entries[self.result["afterHuge"][0]["id"]]["state"], "in-use")

    def test_the_same_runtime_answers_after_a_protocol_rejection(self):
        self.assertEqual(self.result["smallResult"]["outcome"], {"kind": "ok"})
        self.assertIn("small", self.result["smallResult"]["outputs"][0]["text"])
        self.assertEqual(self.result["afterSmall"][0]["state"], "in-use")

    def test_a_large_result_frame_is_not_a_death(self):
        self.assertEqual(self.result["bigOutput"]["outcome"], {"kind": "ok"})
        self.assertGreater(len(self.result["bigOutput"]["outputs"]), 800)
        self.assertEqual(self.result["afterBigOutput"][0]["state"], "in-use")
