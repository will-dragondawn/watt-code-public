"""runtime-permissions AC-1..AC-4 on the target DSH, under the real Seatbelt write rules.

Run from a terminal without an outer sandbox: nested Seatbelt fails there,
and a seat's danger-full-access profile would make the write checks meaningless.
"""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f1_env  # noqa: E402

HELPER = HELPERS / "rp-target-dsh.mts"
FIXED = (
    "Not executed: the session's permission changed after this runtime was started. "
    "The user must create and select a new runtime, or switch the permission to workspace-write."
)


def run(name: str) -> dict:
    return f1_env.run_scenario(name, helper_source=HELPER, timeout=240)


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac1RuntimeFollowsTheMode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac1")

    def test_workspace_write_writes_the_project_but_not_its_sibling(self):
        ws = self.r["workspace-write"]
        self.assertEqual(ws["ran"]["kind"], "ok")
        self.assertEqual(ws["ran"]["text"].split()[-2:], ["ok", "PermissionError"])
        self.assertEqual(
            (ws["inside"], ws["outside"], ws["sandbox"]),
            (True, False, "workspace-write"),
        )

    def test_danger_full_access_writes_the_sibling_too(self):
        full = self.r["danger-full-access"]
        self.assertEqual(full["ran"]["text"].split()[-2:], ["ok", "ok"])
        self.assertEqual(
            (full["inside"], full["outside"], full["sandbox"]),
            (True, True, "danger-full-access"),
        )

    def test_both_runtimes_were_created_automatically(self):
        self.assertEqual({m["state"] for m in self.r.values()}, {"in-use"})


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac2SwitchMarksLocksAndRefuses(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac2")

    def test_list_reports_the_new_mode(self):
        self.assertEqual(self.r["listed"]["permissionChanged"], "danger-full-access")
        self.assertEqual(self.r["listed"]["sandbox"], "workspace-write")

    def test_execution_is_refused_with_the_fixed_text_and_nothing_runs(self):
        self.assertEqual(self.r["direct"]["kind"], "permission_changed")
        self.assertEqual(self.r["modelResult"], FIXED)
        self.assertFalse(self.r["sentinelExists"])

    def test_a_job_started_before_the_switch_finishes(self):
        self.assertTrue(self.r["jobFinished"])

    def test_switching_back_keeps_the_variables(self):
        self.assertIsNone(self.r["listedBack"])
        self.assertEqual(
            (self.r["back"]["kind"], self.r["back"]["text"].split()[-1]), ("ok", "42")
        )

    def test_after_a_host_restart_the_mismatch_shows_before_any_message(self):
        self.assertEqual(self.r["afterRestart"], "danger-full-access")


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac3NoAutomaticReplacement(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac3")

    def test_a_switch_replaces_nothing(self):
        self.assertTrue(self.r["sameIds"])
        self.assertTrue(self.r["boundStill"])

    def test_a_new_runtime_takes_the_new_mode_and_the_old_one_dies_with_a_notice(self):
        self.assertEqual(self.r["freshSandbox"], "danger-full-access")
        self.assertEqual(self.r["freshRan"]["kind"], "ok")
        self.assertEqual(self.r["oldState"], "dead")
        self.assertIn({"reason": "switched", "variables": "lost"}, self.r["notices"])

    def test_selecting_a_runtime_of_the_old_mode_is_mismatched_at_once(self):
        self.assertEqual(self.r["spare"], "danger-full-access")
        self.assertEqual(self.r["spareRan"]["kind"], "permission_changed")


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac4WorktreeCommits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac4")

    def test_add_commit_stash_checkout_branch_delete_and_gc_succeed_without_lock_errors(
        self,
    ):
        self.assertEqual(self.r["git"]["kind"], "ok")
        self.assertEqual(
            self.r["git"]["text"].split()[-7:], ["0", "0", "0", "0", "0", "0", "False"]
        )
        self.assertEqual(self.r["mainLog"][0], "from-runtime")

    def test_the_main_checkout_stays_closed_while_hooks_and_config_are_writable(self):
        # owner 2026-11-24: the whole main .git is granted (DSH cannot keep hooks and config closed).
        self.assertEqual(
            self.r["closed"]["text"].split()[-3:], ["ok", "ok", "PermissionError"]
        )
        self.assertEqual((self.r["mainA"], self.r["hookExists"]), ("a\n", True))

    def test_a_git_file_pointing_outside_opens_nothing(self):
        self.assertEqual(
            self.r["outside"]["text"].split()[-2:], ["PermissionError"] * 2
        )


if __name__ == "__main__":
    unittest.main()
