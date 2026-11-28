"""F4 AC-2 / AC-4 / AC-6 unit: order, predictions and denominator, interrupted runs."""

import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from watt_bench import worker  # noqa: E402


class Order(unittest.TestCase):
    def test_first_runner_alternates_from_the_seed(self):
        names = ["dsh-native", "watt-code"]
        self.assertEqual(
            [worker.order_for(names, 0, i)[0] for i in range(4)],
            ["dsh-native", "watt-code", "dsh-native", "watt-code"],
        )
        self.assertEqual(worker.order_for(names, 1, 0)[0], "watt-code")


class Predictions(unittest.TestCase):
    def test_one_attempt_is_one_line_and_a_crash_is_an_empty_patch(self):
        run = Path(tempfile.mkdtemp(prefix="run-"))
        self.addCleanup(shutil.rmtree, run, ignore_errors=True)
        done = run / "results" / "a" / "x" / "1"
        done.mkdir(parents=True)
        (done / "patch.diff.gz").write_bytes(gzip.compress(b"diff --git a/f b/f\n"))
        self.assertEqual(
            worker.prediction(run, "a", "x"),
            {
                "instance_id": "a",
                "model_name_or_path": "x",
                "model_patch": "diff --git a/f b/f\n",
            },
        )
        self.assertEqual(worker.prediction(run, "b", "x")["model_patch"], "")


def sleeper(run: Path, **popen) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", str(run)], **popen
    )


class Interrupted(unittest.TestCase):
    def test_a_dead_worker_marks_the_run_and_stops_recorded_processes(self):
        run = Path(tempfile.mkdtemp(prefix="run-"))
        self.addCleanup(shutil.rmtree, run, ignore_errors=True)
        dead = subprocess.Popen(["true"])
        dead.wait()
        # Like a real DSH, the recorded process names the run directory on its command line.
        orphan = sleeper(run, start_new_session=True)
        worker.write_json(
            run / "state.json",
            {
                "status": "running",
                "worker_pid": dead.pid,
                "pids": {"x": orphan.pid},
                "homes": {},
            },
        )
        (run / "work" / "abc" / "repo").mkdir(parents=True)
        self.assertTrue(worker.mark_interrupted(run))
        self.assertFalse((run / "work").exists())
        self.assertEqual(
            json.loads((run / "state.json").read_text())["status"], "interrupted"
        )
        deadline = time.monotonic() + 5
        while orphan.poll() is None and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertIsNotNone(orphan.poll())

    def test_a_killed_child_worker_is_not_mistaken_for_a_live_one(self):
        run = Path(tempfile.mkdtemp(prefix="run-"))
        self.addCleanup(shutil.rmtree, run, ignore_errors=True)
        child = subprocess.Popen(["sleep", "60"])
        child.kill()
        time.sleep(0.2)  # a zombie now: killed, not yet reaped
        worker.write_json(
            run / "state.json",
            {"status": "running", "worker_pid": child.pid, "pids": {}, "homes": {}},
        )
        self.assertTrue(worker.mark_interrupted(run))

    def test_a_live_worker_is_left_alone(self):
        run = Path(tempfile.mkdtemp(prefix="run-"))
        self.addCleanup(shutil.rmtree, run, ignore_errors=True)
        live = sleeper(run)
        self.addCleanup(live.kill)
        worker.write_json(
            run / "state.json",
            {"status": "running", "worker_pid": live.pid, "pids": {}, "homes": {}},
        )
        self.assertFalse(worker.mark_interrupted(run))

    def test_reused_pids_are_neither_a_live_worker_nor_signalled(self):
        run = Path(tempfile.mkdtemp(prefix="run-"))
        self.addCleanup(shutil.rmtree, run, ignore_errors=True)
        # Processes of someone else that now hold the recorded worker pid and process group id.
        stranger = subprocess.Popen(["sleep", "60"], start_new_session=True)
        self.addCleanup(stranger.kill)
        worker.write_json(
            run / "state.json",
            {
                "status": "running",
                "worker_pid": os.getpid(),
                "pids": {"x": stranger.pid},
                "homes": {},
            },
        )
        self.assertTrue(worker.mark_interrupted(run))
        time.sleep(0.5)
        self.assertIsNone(stranger.poll())


class StoppedRuns(unittest.TestCase):
    def test_a_stop_on_the_last_attempt_is_not_judged(self):
        run = Path(tempfile.mkdtemp(prefix="run-"))
        self.addCleanup(shutil.rmtree, run, ignore_errors=True)
        w = worker.Worker.__new__(worker.Worker)
        w.dir, w.run = (
            run,
            {
                "contestants": [{"name": "x"}],
                "seed": 0,
                "model": "m",
                "wallclock_min": 1,
            },
        )
        w.state = {"excluded": [], "done": [], "pids": {}, "homes": {}}
        w.problem_set = {"instances": [{"id": "i1"}], "source": {}}
        w.contestants, w.crashes, w.dshes = {"x": object()}, {"x": 0}, {"x": object()}
        w.log = lambda m: None
        w.judgments, w.lock = worker.queue.Queue(), worker.threading.Lock()

        class Work:
            failed = None
            root = run / "work" / "w"

        def fake_attempt(**kwargs):
            (run / "stop").touch()  # the stop arrives during the attempt
            return {"ending": "stopped"}

        original_prepare, original_run = (
            worker.workdir.prepare,
            worker.attempt.run_attempt,
        )
        worker.workdir.prepare = lambda instance, root: Work()
        worker.attempt.run_attempt = fake_attempt
        self.addCleanup(setattr, worker.workdir, "prepare", original_prepare)
        self.addCleanup(setattr, worker.attempt, "run_attempt", original_run)
        self.assertEqual(w.execute(), "stopped")
        self.assertTrue(
            w.judgments.empty()
        )  # an attempt cut off by the stop is not judged


class Judging(unittest.TestCase):
    def test_each_attempt_is_judged_alone_and_failures_are_kept(self):
        run = Path(tempfile.mkdtemp(prefix="run-"))
        self.addCleanup(shutil.rmtree, run, ignore_errors=True)
        w = worker.Worker.__new__(worker.Worker)
        w.dir, w.run = run, {"id": "r1"}
        w.problem_set = {"instances": [], "source": {"tasks_commit": "c1"}}
        w.contestants = {"x": None}
        w.state, w.lock, w.judge_failures = {}, worker.threading.Lock(), 0
        w.log = lambda m: None
        w.judgments = worker.queue.Queue()
        for instance in ("a", "b"):
            (run / "results" / instance / "x" / "1").mkdir(parents=True)
        calls = []

        def fake_judge(problem_set, predictions, run_id, contestant, instance):
            calls.append((instance, predictions.read_text().count("\n")))
            if instance == "b":
                raise RuntimeError("no docker")
            return {"resolved_ids": [instance]}

        gold_checked, removed = [], []

        def fake_gold(problem_set, instance):
            gold_checked.append(instance)
            return False

        for name, fake in (
            ("judge", fake_judge),
            ("gold_resolved", fake_gold),
            ("remove_image", removed.append),
        ):
            self.addCleanup(
                setattr, worker.panda_link, name, getattr(worker.panda_link, name)
            )
            setattr(worker.panda_link, name, fake)
        self.addCleanup(setattr, worker.gold, "PATH", worker.gold.PATH)
        worker.gold.PATH = run / "gold.json"
        for item in (("a", "x"), ("b", "x"), None):
            w.judgments.put(item)
        w.judge_attempts()
        self.assertEqual(calls, [("a", 1), ("b", 1)])
        self.assertEqual(
            worker.read_json(run / "results" / "a" / "x" / "1" / "judge.json"),
            {"resolved_ids": ["a"]},
        )
        self.assertTrue(
            (run / "results" / "b" / "x" / "1" / "judge-error.txt").exists()
        )
        self.assertEqual(w.judge_failures, 1)
        self.assertIsNone(w.state["judging"])
        # Nobody solved b: its gold patch is checked once and the verdict kept; every image is dropped.
        self.assertEqual(gold_checked, ["b"])
        self.assertEqual(worker.gold.unjudgeable(worker.gold.load(), "c1"), {"b"})
        self.assertEqual(removed, ["a", "b"])
        w.judgments.put(("b", "x"))
        w.judgments.put(None)
        w.judge_attempts()
        self.assertEqual(gold_checked, ["b"])  # known on this commit: not checked again


class DshSetup(unittest.TestCase):
    def worker_with(self, recorded, recipe_swap, replies):
        run = Path(tempfile.mkdtemp(prefix="run-"))
        self.addCleanup(shutil.rmtree, run, ignore_errors=True)
        events = []

        class Recipe:
            setup = "watt-runtime"
            swap_settings = recipe_swap

            def render_patch(self, *args):
                return {}

        class FakeDsh:
            class process:
                pid = 4242

            def manage(self, request):
                events.append(("manage", request["settings"]))
                reply = replies.pop(0)
                if reply is not None:
                    raise reply

            def stop(self):
                events.append(("stop",))

        w = worker.Worker.__new__(worker.Worker)
        w.dir = run
        w.run = {
            "contestants": [recorded],
            "model": "m",
            "python": "p",
            "target_dsh": "t",
        }
        w.state = {"pids": {}, "homes": {}}
        w.contestants, w.dshes, w.semantic = {"x": Recipe()}, {}, None
        w.lock = worker.threading.Lock()
        originals = worker.providers.load, worker.Dsh.start
        worker.providers.load = lambda: {"plugins": []}
        worker.Dsh.start = staticmethod(
            lambda *args: events.append(("start",)) or FakeDsh()
        )
        self.addCleanup(setattr, worker.providers, "load", originals[0])
        self.addCleanup(setattr, worker.Dsh, "start", originals[1])
        return w, events

    def test_an_instance_whose_setup_failed_is_stopped_and_not_reused(self):
        swap = {"v": 2, "highPercent": 30, "lowPercent": 15, "keepCycles": 1}
        w, events = self.worker_with(
            {"name": "x", "swap_settings": swap}, swap, [worker.DshError("no"), None]
        )
        with self.assertRaises(worker.DshError):
            w.dsh_for("x")
        self.assertEqual(w.dshes, {})
        self.assertEqual(w.state, {"pids": {}, "homes": {}})
        w.dsh_for("x")
        self.assertEqual(
            events,
            [("start",), ("manage", swap), ("stop",), ("start",), ("manage", swap)],
        )
        self.assertEqual(w.state["pids"], {"x": 4242})
        w.dsh_for("x")  # kept now
        self.assertEqual(len(events), 5)

    def test_the_swap_settings_are_the_ones_the_run_recorded(self):
        recorded = {"v": 2, "highPercent": 30, "lowPercent": 15, "keepCycles": 1}
        w, events = self.worker_with(
            {"name": "x", "swap_settings": recorded},
            {"v": 2, "highPercent": 60, "lowPercent": 20, "keepCycles": 1},
            [None],
        )
        w.dsh_for("x")
        self.assertEqual(events, [("start",), ("manage", recorded)])
        # A run recorded without them sets none, whatever the recipe says now.
        w, events = self.worker_with({"name": "x"}, recorded, [])
        w.dsh_for("x")
        self.assertEqual(events, [("start",)])


if __name__ == "__main__":
    unittest.main()
