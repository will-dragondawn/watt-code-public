"""F4 AC-6 unit: reports compare only like with like; product code never refers to the bench."""

import gzip
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

BENCH = Path(__file__).resolve().parents[2]
REPO = BENCH.parent
sys.path.insert(0, str(BENCH))
sys.path.insert(0, str(REPO / "scripts"))
import check_bench_boundary  # noqa: E402
from watt_bench import server, worker  # noqa: E402


def make_run(runs: Path, run_id: str, problem_set: str, model: str) -> Path:
    run = runs / run_id
    (run / "results" / "i1" / "x" / "1").mkdir(parents=True)
    worker.write_json(
        run / "run.json",
        {
            "v": 1,
            "id": run_id,
            "problem_set": problem_set,
            "instances": 1,
            "model": model,
            "contestants": [{"name": "x", "dirty": False}],
        },
    )
    worker.write_json(
        run / "state.json", {"status": "done", "done": [], "excluded": []}
    )
    result = run / "results" / "i1" / "x" / "1"
    worker.write_json(
        result / "attempt.json",
        {
            "instance": "i1",
            "repo": "o/r",
            "contestant": "x",
            "ending": "complete",
            "prompt_accepted_at": 0,
            "ended_at": 10_000,
            "suspected_contamination": [],
        },
    )
    log = "\n".join(
        json.dumps(r)
        for r in (
            {"type": "step/start", "time": 100, "data": {"turn": 1, "step": 1}},
            {
                "type": "assistant/message",
                "time": 200,
                "data": {
                    "turn": 1,
                    "step": 1,
                    "usage": {"inputTokens": 7, "outputTokens": 1},
                },
            },
        )
    )
    (result / "session.jsonl.gz").write_bytes(gzip.compress(log.encode()))
    return run


class Report(unittest.TestCase):
    def setUp(self):
        self.runs = Path(tempfile.mkdtemp(prefix="runs-"))
        self.addCleanup(shutil.rmtree, self.runs, ignore_errors=True)
        self.set_id = "abcd1234-1"

    def test_same_problem_set_and_model_compare_otherwise_refused(self):
        a = make_run(self.runs, "a", self.set_id, "m1")
        b = make_run(self.runs, "b", self.set_id, "m1")
        c = make_run(self.runs, "c", self.set_id, "m2")
        result = server.report([a, b])
        self.assertEqual([r["label"] for r in result["rows"]], ["x @ a", "x @ b"])
        (problem,) = result["problems"]
        self.assertEqual(problem["instance"], "i1")
        self.assertEqual([s["label"] for s in problem["series"]], ["x @ a", "x @ b"])
        self.assertEqual(problem["series"][0]["points"], [{"t": 200, "context": 7}])
        self.assertEqual(server.run_view(a)["contestants"][0]["finished"], 1)
        with self.assertRaises(server.ReportError):
            server.report([a, c])


class Verdicts(unittest.TestCase):
    def test_each_attempt_counts_once_judged_and_pending_is_not_a_miss(self):
        run = Path(tempfile.mkdtemp(prefix="run-"))
        self.addCleanup(shutil.rmtree, run, ignore_errors=True)
        for instance in ("a", "b", "c"):
            (run / "results" / instance / "x" / "1").mkdir(parents=True)
        worker.write_json(
            run / "results" / "a" / "x" / "1" / "judge.json", {"resolved_ids": ["a"]}
        )
        worker.write_json(
            run / "results" / "b" / "x" / "1" / "judge.json", {"resolved_ids": []}
        )
        judged = server._judged(run, "x", 4)
        self.assertEqual((judged["resolved"], judged["denominator"]), (1, 4))
        self.assertEqual(
            [server.solved(judged, i) for i in ("a", "b", "c")], [True, False, None]
        )
        self.assertEqual(server.judge_state(judged, "c", active=True), "pending")
        self.assertEqual(server.judge_state(judged, "c", active=False), "none")
        self.assertIsNone(server._judged(run, "nobody", 4))


class Gold(unittest.TestCase):
    def test_failed_gold_counts_on_its_commit_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gold.json"
            server.gold.record("a", "c1", False, path)
            server.gold.record("b", "c1", True, path)
            records = server.gold.load(path)
            self.assertEqual(server.gold.unjudgeable(records, "c1"), {"a"})
            self.assertEqual(server.gold.unjudgeable(records, "c2"), set())
            self.assertTrue(server.gold.known(records, "b", "c1"))
            self.assertFalse(server.gold.known(records, "b", "c2"))
            self.assertEqual(
                server.panda_link.image_name("django__django-11099"),
                "swebench/sweb.eval.x86_64.django_1776_django-11099:latest",
            )


class Boundary(unittest.TestCase):
    def test_a_product_reference_to_the_bench_fails(self):
        root = Path(tempfile.mkdtemp(prefix="boundary-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        (root / "packages" / "p").mkdir(parents=True)
        (root / "packages" / "p" / "ok.py").write_text("import os\n")
        self.assertEqual(check_bench_boundary.problems(root), [])
        (root / "packages" / "p" / "bad.py").write_text("import bench\n")
        self.assertEqual(len(check_bench_boundary.problems(root)), 1)
        done = subprocess.run(
            [
                sys.executable,
                str(REPO / "scripts" / "check_bench_boundary.py"),
                str(root),
            ]
        )
        self.assertEqual(done.returncode, 1)

    def test_the_real_tree_is_clean(self):
        self.assertEqual(check_bench_boundary.problems(REPO), [])


if __name__ == "__main__":
    unittest.main()
