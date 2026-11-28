"""runtime-auto-create AC-5 unit: the bench waits for the host's runtime; a timeout stops what the session holds and raises."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PARALLEL = True

BENCH = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BENCH))
from watt_bench import attempt  # noqa: E402
from watt_bench.dsh import DshError  # noqa: E402


class FakeDsh:
    """Answers manage(list) from a script of snapshots and records every other request."""

    def __init__(self, snapshots):
        self.snapshots = list(snapshots)
        self.requests = []

    def manage(self, request):
        self.requests.append(request)
        if request["method"] == "list":
            return (
                self.snapshots.pop(0) if len(self.snapshots) > 1 else self.snapshots[0]
            )
        return None


def summary(runtime, session, state):
    return {"id": runtime, "sessionId": session, "state": state}


class WaitAutoRuntime(unittest.TestCase):
    def test_returns_the_in_use_runtime_of_this_session_once_it_appears(self):
        dsh = FakeDsh(
            [
                [],
                [
                    summary("r-other", "s-other", "in-use"),
                    summary("r-new", None, "new"),
                ],
                [
                    summary("r-other", "s-other", "in-use"),
                    summary("r-mine", "s1", "in-use"),
                ],
            ]
        )
        with mock.patch.object(attempt.time, "sleep"):
            self.assertEqual(attempt.wait_auto_runtime(dsh, "s1", 60), "r-mine")
        self.assertEqual({r["method"] for r in dsh.requests}, {"list"})

    def test_timeout_stops_the_sessions_non_dead_runtimes_and_raises(self):
        # The last poll sees nothing; a selection landing after it is still stopped.
        dsh = FakeDsh(
            [
                [
                    summary("r-dead", "s1", "dead"),
                    summary("r-other", "s-other", "in-use"),
                ],
                [
                    summary("r-dead", "s1", "dead"),
                    summary("r-late", "s1", "in-use"),
                    summary("r-other", "s-other", "in-use"),
                ],
            ]
        )
        clock = iter([0.0, 0.1, 61.0])
        with (
            mock.patch.object(attempt.time, "sleep"),
            mock.patch.object(attempt.time, "monotonic", lambda: next(clock)),
        ):
            with self.assertRaises(DshError) as caught:
                attempt.wait_auto_runtime(dsh, "s1", 60)
        self.assertIn("no runtime prepared for s1 within 60s", str(caught.exception))
        stops = [r["runtimeId"] for r in dsh.requests if r["method"] == "stop"]
        self.assertEqual(stops, ["r-late"])


class RunAttemptTimeout(unittest.TestCase):
    def test_timeout_is_recorded_as_crash_reason_with_the_attempt_keys_unchanged(self):
        """The crash path of run_attempt records the DshError; no prompt is sent."""

        tmp = Path(tempfile.mkdtemp(prefix="auto-runtime-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        repo = tmp / "work" / "repo"
        repo.mkdir(parents=True)
        dsh = mock.Mock()
        dsh.create_session.return_value = "s1"
        dsh.manage.return_value = []
        dsh.session_log.return_value = None
        dsh.child_logs.return_value = []
        contestant = mock.Mock(
            setup="watt-runtime", goal_after_prompt=False, preset="watt-code"
        )
        contestant.name = "watt"
        work = mock.Mock(repo=repo, root=tmp / "work")
        instance = {"id": "x__y-1", "repo": "x/y", "base_commit": "HEAD"}
        with (
            mock.patch.object(attempt, "AUTO_RUNTIME_TIMEOUT_S", 0),
            mock.patch.object(attempt, "collect_patch", return_value=b""),
        ):
            record = attempt.run_attempt(
                dsh=dsh,
                contestant=contestant,
                instance=instance,
                work=work,
                order=0,
                n=1,
                model="p/m",
                wallclock_ms=1000,
                run_dir=tmp,
                results=tmp / "results",
                log=lambda _: None,
            )
        self.assertEqual(record["ending"], "crashed")
        self.assertIn("no runtime prepared for s1", record["crash_reason"])
        dsh.prompt.assert_not_called()
        self.assertEqual(
            set(record),
            {
                "v",
                "instance",
                "repo",
                "contestant",
                "n",
                "order",
                "ending",
                "crash_reason",
                "prompt_accepted_at",
                "ended_at",
                "last_call_end_at",
                "webhook_calls",
                "suspected_contamination",
                "session_id",
                "patch_bytes",
            },
        )


if __name__ == "__main__":
    unittest.main()
