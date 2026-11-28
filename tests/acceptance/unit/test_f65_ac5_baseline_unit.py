"""F6.5 AC-5 (the offline part): the baseline command, its table and the recount.

The command runs against the scripted provider on a small sample set of its
own: every question gets its verdict from v2's judge, the result file holds
what the table row is computed from, and ``--check`` notices a row that no
longer matches its file. The committed table is recounted the same way.
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "packages" / "semantic-service" / "tests"))
import environment  # noqa: E402

environment.enter()

import stack  # noqa: E402

FOUND = "What is the needle value?"
ABSENT = "Who approved the release?"
SCRIPT = {
    "answers": {FOUND: "the value is needle-42", ABSENT: ""},
    "needles": {FOUND: "needle-42"},
}
QUESTIONS = [
    {"question_id": "found", "text": FOUND, "expected_all": ["needle-42"], "citation_contains": ["the needle-42 line"], "expect_unanswered": False},
    {"question_id": "wrong", "text": FOUND, "expected_all": ["needle-43"], "citation_contains": [], "expect_unanswered": False},
    {"question_id": "absent", "text": ABSENT, "expected_all": [], "citation_contains": [], "expect_unanswered": True},
    {"question_id": "found@sections", "text": FOUND, "expected_all": ["needle-42"], "citation_contains": ["the needle-42 line"], "expect_unanswered": False,
     "sections": {"notes.txt": [[29, 33]]}},
    {"question_id": "absent@sections", "text": FOUND, "expected_all": [], "citation_contains": [], "expect_unanswered": True,
     "sections": {"notes.txt": [[1, 20]]}},
]  # fmt: skip


def baseline(*arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "baseline.run", *arguments],
        capture_output=True, text=True, cwd=environment.PACKAGE, timeout=120,
    )  # fmt: skip


class Baseline(unittest.TestCase):
    def test_a_run_writes_its_result_file_and_a_row_that_the_recount_confirms(self) -> None:  # fmt: skip
        running = stack.Stack(SCRIPT)
        self.addCleanup(running.stop)
        out = running.root / "baseline"
        documents = out / "samples" / "small" / "documents"
        documents.mkdir(parents=True)
        (documents / "notes.txt").write_text(stack.numbered(60, {30: "the needle-42 line"}))  # fmt: skip
        (out / "samples" / "small" / "questions.json").write_text(json.dumps(QUESTIONS))
        (out / "prices.toml").write_text(
            '[models."configured-model"]\ninput = 2.0\ncache_read = 1.0\noutput = 10.0\n'
        )
        options = ["--dir", str(running.directory), "--samples", str(out / "samples"), "--out", str(out)]  # fmt: skip
        done = baseline(
            *options, "--label", "first", "--runs", "2", "--note", "baseline"
        )
        self.assertEqual(done.returncode, 0, done.stderr)

        record = json.loads((out / "results" / "first.json").read_text())
        self.assertEqual(
            (record["model"], len(record["runs"])), ("configured-model", 2)
        )
        for run in record["runs"]:
            self.assertEqual(
                [(q["question_id"], q["passed"]) for q in run],
                [("found", True), ("wrong", False), ("absent", True), ("found@sections", True), ("absent@sections", True)],
            )  # fmt: skip
            # Only the selected lines were sent: fewer tokens than the whole file.
            self.assertLess(run[3]["input_tokens"], run[0]["input_tokens"])
            self.assertEqual(run[1]["reasons"], ["answer missing 'needle-43'"])
            for question in run:
                fresh = question["input_tokens"] - question["cache_read_tokens"]
                dollars = (fresh * 2 + question["cache_read_tokens"] * 1 + question["output_tokens"] * 10) / 1e6  # fmt: skip
                self.assertAlmostEqual(question["dollars"], dollars)
        self.assertNotIn(stack.KEY, json.dumps(record))
        table = (out / "RESULTS.md").read_text()
        self.assertIn("| first | configured-model | 4/5, 4/5 |", table)
        # The pairs set side by side: the same question on the whole file and on a section.
        self.assertRegex(
            table.rstrip(),
            r"\| baseline \| small/found: [\d.]+s \$[\d.]+ → [\d.]+s \$[\d.]+; "
            r"small/absent: [\d.]+s \$[\d.]+ → [\d.]+s \$[\d.]+ \|$",
        )
        self.assertEqual(baseline("--out", str(out), "--check").returncode, 0)

        # A row changed by hand no longer follows from its file.
        (out / "RESULTS.md").write_text(table.replace("4/5, 4/5", "5/5, 5/5"))
        failed = baseline("--out", str(out), "--check")
        self.assertEqual(failed.returncode, 1)
        self.assertIn("no result file gives", failed.stderr)

    def test_a_read_that_failed_does_not_pass_as_unanswered(self) -> None:
        running = stack.Stack({**SCRIPT, "rules": [{"status": 500}]})
        self.addCleanup(running.stop)
        out = running.root / "baseline"
        documents = out / "samples" / "small" / "documents"
        documents.mkdir(parents=True)
        (documents / "notes.txt").write_text(stack.numbered(20, {}))
        (out / "samples" / "small" / "questions.json").write_text(json.dumps([QUESTIONS[2]]))  # fmt: skip
        (out / "prices.toml").write_text(
            '[models."configured-model"]\ninput = 2.0\ncache_read = 1.0\noutput = 10.0\n'
        )
        done = baseline(
            "--dir", str(running.directory), "--samples", str(out / "samples"),
            "--out", str(out), "--label", "down", "--runs", "1",
        )  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)
        (question,) = json.loads((out / "results" / "down.json").read_text())["runs"][0]
        self.assertEqual(
            (question["passed"], question["status"], question["reasons"]),
            (False, "partial", ["expected unanswered, got partial"]),
        )

    def test_a_model_without_prices_is_refused_before_any_request(self) -> None:
        running = stack.Stack(SCRIPT)
        self.addCleanup(running.stop)
        with tempfile.TemporaryDirectory() as out:
            (Path(out) / "prices.toml").write_text("[models]\n")
            done = baseline(
                "--dir", str(running.directory), "--out", out, "--label", "x"
            )
        self.assertEqual(done.returncode, 2)
        self.assertIn("no prices for configured-model", done.stderr)
        self.assertEqual(running.provider_log(), [])

    def test_the_committed_table_follows_from_the_committed_result_files(self) -> None:
        done = baseline("--check")
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
