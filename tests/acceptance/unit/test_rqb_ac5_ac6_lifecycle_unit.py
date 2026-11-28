"""runtime-quick-bind AC-5/AC-6 unit: per-session selection events and model notices.

AC-5: a watcher sees its own session's changes only, in order, each with the
value; an unchanged selection and a failed one produce no event.
AC-6: a first bind says the variables start empty, an explicit stop tells the
model nothing, a rebind after stop or crash carries one lost-variables
reminder, and a crash reports the failure without a variables sentence.
"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
HELPER = Path(__file__).resolve().parent / "helpers" / "rqb_unit.mjs"
PLUGIN = ROOT / "packages" / "dsh-plugin"
DIST = PLUGIN / "dist"
A = "rt1_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
B = "rt1_bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


@unittest.skipUnless(
    (DIST / "runtime-manager.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class RuntimeQuickBindLifecycleUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            ["node", "-e", "import(process.argv[1]).then(m => m.lifecycle()).then(r => console.log(JSON.stringify(r)))", HELPER.as_uri()],
            env={**os.environ, "F15_PLUGIN_ROOT": str(PLUGIN)},
            capture_output=True,
            text=True,
            timeout=120,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stdout + completed.stderr)
        cls.r = json.loads(completed.stdout.strip().splitlines()[-1])

    def test_a_first_bind_reports_a_new_runtime_with_empty_variables(self):
        """AC-6 (R7): the first binding never claims a previous runtime existed."""
        first = self.r["afterFirst"]
        self.assertEqual(self.r["attempts"]["first"], "ok")
        self.assertEqual([notice["reason"] for notice in first["pending"]], ["selected"])
        notice = first["pending"][0]
        self.assertEqual((notice["variables"], notice["previous"], notice["current"]), ("empty", None, A))
        sentence = notice["text"].splitlines()[-1]
        self.assertNotIn("previous runtime", sentence)
        self.assertNotIn("discard", sentence)

    def test_each_change_reaches_its_own_session_only_and_in_order(self):
        """AC-5 (R4, R6-R7): stop then rebind is A, then empty, then B; no other session."""
        self.assertEqual(
            self.r["afterRebind"]["selection"],
            [["s1", A], ["s1", None], ["s1", B]],
        )
        # s2 was never selected successfully, so it never appears; s3's own
        # rebind is s3's event, not a leak from s1's.
        self.assertFalse(any(session == "s2" for session, _ in self.r["afterCrash"]["selection"]))
        # The runtime set has its own signal; selection events are not a list refresh.
        self.assertGreater(self.r["runtimes"], 0)

    def test_a_stopped_runtime_tells_the_model_nothing(self):
        """AC-6 (R7): an explicit stop queues no notice and leaves no selection."""
        self.assertEqual(self.r["attempts"]["stop"], "ok")
        self.assertIsNone(self.r["afterStop"]["runtimeId"])
        self.assertEqual(
            [notice["reason"] for notice in self.r["afterStop"]["pending"]], ["selected"]
        )

    def test_a_rebind_after_a_stop_carries_the_lost_variables_reminder(self):
        """AC-6 (R7): one switched notice, after the failure one if any, never before."""
        pending = self.r["afterRebind"]["pending"]
        self.assertEqual([notice["reason"] for notice in pending], ["selected", "switched"])
        switched = pending[-1]
        self.assertEqual((switched["variables"], switched["current"]), ("lost", B))
        self.assertIn("discarded", switched["text"].splitlines()[-1])

    def test_a_selection_that_did_not_change_is_not_an_event(self):
        """AC-5 (R7): selecting the runtime already selected changes and reports nothing."""
        self.assertEqual(self.r["attempts"]["same"], "ok")
        self.assertEqual(self.r["afterSame"]["selection"], self.r["afterFirst"]["selection"])
        self.assertEqual(len(self.r["afterSame"]["pending"]), 1)

    def test_a_failed_row_binds_nothing_and_blocks_nothing(self):
        """AC-3/AC-5: a failing selection leaves every binding as it was and sends no event."""
        self.assertNotEqual(self.r["attempts"]["failed"], "ok")
        failed = self.r["afterFailed"]
        self.assertTrue(failed["unchanged"])
        self.assertFalse(failed["hasBinding"])

    def test_shutdown_stops_every_bound_runtime_and_says_nothing(self):
        """AC-6 (R7): the wrapper's answer "yes" is a recorded stop, not a crash."""
        import json as _json  # noqa: PLC0415
        import subprocess as _subprocess  # noqa: PLC0415

        completed = _subprocess.run(
            ["node", "-e", "import(process.argv[1]).then(m => m.stopAllLive()).then(r => console.log(JSON.stringify(r)))", HELPER.as_uri()],
            env={**os.environ, "F15_PLUGIN_ROOT": str(PLUGIN)},
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        r = _json.loads(completed.stdout.strip().splitlines()[-1])
        self.assertEqual(r["failed"], [])
        self.assertEqual(len(r["stopped"]), 3)
        # Every live runtime goes, bound or not: the prompt counts them all.
        self.assertEqual(r["states"], {"one": "dead", "two": "dead", "free": "dead"})  # fmt: skip
        self.assertEqual(r["bindings"], {"s1": None, "s2": None})
        # No notice: the next model request hears nothing about this stop.
        self.assertEqual(r["notices"], [0, 0])

    def test_a_loaded_session_without_a_policy_is_refused_and_its_log_is_never_read(self):
        """AC-3: the stored log is the cold session's source; a loaded one needs the policy."""
        completed = subprocess.run(
            ["node", "-e", "import(process.argv[1]).then(m => m.loadedSessionWithoutPolicy()).then(r => console.log(JSON.stringify(r)))", HELPER.as_uri()],
            env={**os.environ, "F15_PLUGIN_ROOT": str(PLUGIN)},
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        outcome = json.loads(completed.stdout.strip().splitlines()[-1])
        self.assertEqual(outcome["message"], "unknown session")
        self.assertEqual(outcome["resolveCalls"], 0)
        self.assertEqual(outcome["logOpened"], 0)

    def test_a_change_before_the_first_pull_is_the_second_item(self):
        """AC-5 (R7): the ready item is the value at subscribe time, never a later one."""
        import json as _json  # noqa: PLC0415
        import subprocess as _subprocess  # noqa: PLC0415

        completed = _subprocess.run(
            ["node", "-e", "import(process.argv[1]).then(m => m.streamRace()).then(r => console.log(JSON.stringify(r)))", HELPER.as_uri()],
            env={**os.environ, "F15_PLUGIN_ROOT": str(PLUGIN)},
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        race = _json.loads(completed.stdout.strip().splitlines()[-1])
        self.assertEqual(race["first"]["current"], "rt1_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
        self.assertEqual(race["second"]["current"], "rt1_bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")

    def test_a_crash_reports_the_failure_and_the_rebind_reports_the_loss(self):
        """AC-6 (R7): the whole crash message reports no variable loss; the rebind does."""
        pending = self.r["afterCrash"]["pending"]
        self.assertEqual([notice["reason"] for notice in pending], ["crashed", "switched"])
        # Everything the model receives, fixed JSON line included: a crash
        # declares no variable state at all, so the reminder cannot arrive early.
        self.assertNotIn("lost", pending[0]["text"])
        self.assertNotIn("empty", pending[0]["text"])
        self.assertIsNone(pending[0]["variables"])
        self.assertIn("discarded", pending[1]["text"].splitlines()[-1])
        self.assertEqual(pending[1]["variables"], "lost")


if __name__ == "__main__":
    sys.exit(unittest.main())
