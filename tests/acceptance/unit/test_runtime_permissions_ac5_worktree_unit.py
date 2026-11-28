"""runtime-permissions AC-4, AC-5 (R7, R8; invariant 8): writable roots of a linked worktree.

Invariant 8 refusal test: seven planted .git forms grant nothing, within two
seconds, leave an outside sentinel unchanged, and no git runs (a fake git is
first on PATH).
"""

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


FORMS = (
    "outside",
    "forgedInside",
    "parentNamedWorktrees",
    "selfNamedWorktrees",
    "symlink",
    "hardLink",
    "fifo",
)


@unittest.skipUnless(BUILT, "plugin artifacts are missing; run scripts/build.py")
class RuntimePermissionsWorktree(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("worktree")

    def test_a_linked_worktree_gets_the_main_repository_git_dir(self):
        self.assertEqual(self.r["direct"]["worktree"], self.r["direct"]["expected"])
        self.assertEqual(
            self.r["manager"]["worktree"]["extra"],
            self.r["manager"]["worktreeExpected"],
        )

    def test_a_clone_and_a_plain_directory_get_nothing_extra(self):
        self.assertEqual(
            (self.r["direct"]["clone"], self.r["direct"]["plain"]), ([], [])
        )
        self.assertEqual(
            (self.r["manager"]["clone"]["extra"], self.r["manager"]["plain"]["extra"]),
            ([], []),
        )

    def test_a_common_dir_without_logs_is_still_granted_whole(self):
        self.assertEqual(self.r["direct"]["noLogs"], self.r["direct"]["noLogsExpected"])

    def test_a_common_dir_under_an_already_writable_root_is_not_a_worktree(self):
        self.assertEqual(self.r["direct"]["underWritable"], [])
        self.assertEqual(self.r["manager"]["underTmp"]["extra"], [])

    def test_invariant_8_planted_forms_grant_nothing(self):
        for name in FORMS:
            direct = self.r["forms"][name]
            self.assertEqual(direct["roots"], [], name)
            self.assertLess(direct["ms"], 2000, name)
            self.assertTrue(direct["sentinel"], name)
            managed = self.r["manager"]["forms"][name]
            self.assertEqual(
                (managed["confined"], managed["base"], managed["extra"]),
                (1, True, []),
                name,
            )
            self.assertLess(managed["ms"], 2000, name)
            self.assertTrue(managed["sentinel"], name)

    def test_invariant_8_no_git_runs(self):
        self.assertTrue(self.r["realGit"])
        self.assertFalse(self.r["gitRan"])

    def test_danger_full_access_computes_no_roots(self):
        self.assertEqual(self.r["manager"]["fullAccess"]["confined"], 0)


if __name__ == "__main__":
    unittest.main()
