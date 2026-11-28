"""F4 AC-2 / AC-3 unit: what an attempt collects, contamination marks, and identical prompts."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

BENCH = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BENCH))
from watt_bench import attempt, contestants, netlog, workdir  # noqa: E402


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


class Collect(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="collect-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        up = self.tmp / "up"
        up.mkdir()
        git(up, "init", "-q", "-b", "main")
        (up / "keep.py").write_text("a = 1\n")
        (up / "gone.py").write_text("b = 2\n")
        (up / "blob.bin").write_bytes(bytes(range(256)))
        git(up, "add", ".")
        git(up, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        self.base = git(up, "rev-parse", "HEAD").strip()
        self.url = f"file://{up}"
        self.repo = self.tmp / "work" / "repo"
        workdir.single_commit_repo(self.url, self.base, self.repo, self.tmp / "log")
        for name in ("build", "pkg.egg-info", ".venv"):
            (self.repo / name).mkdir()
            (self.repo / name / "artifact").write_text("setup output")
        workdir.exclude_baseline(self.repo)

    def test_new_deleted_and_binary_changes_apply_on_a_fresh_checkout(self):
        (self.repo / "empty.txt").write_text("")
        (self.repo / "gone.py").unlink()
        (self.repo / "blob.bin").write_bytes(bytes(reversed(range(256))))
        (self.repo / "keep.py").write_text("a = 2\n")
        (self.repo / "build" / "more").write_text("ignored")
        # The contestant commits part of its work; that part must still be collected.
        git(self.repo, "add", "keep.py")
        git(
            self.repo,
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "wip",
        )
        patch = attempt.collect_patch(self.repo, self.base)
        text = patch.decode("utf-8", "replace")
        for name in ("empty.txt", "gone.py", "blob.bin", "keep.py"):
            self.assertIn(name, text)
        for name in ("build/", "egg-info", ".venv"):
            self.assertNotIn(name, text)
        fresh = self.tmp / "fresh"
        workdir.single_commit_repo(self.url, self.base, fresh, self.tmp / "log")
        (self.tmp / "p.diff").write_bytes(patch)
        subprocess.run(
            ["git", "-C", str(fresh), "apply", "--check", str(self.tmp / "p.diff")],
            check=True,
        )


class Contamination(unittest.TestCase):
    def test_other_attempts_and_lookups_of_the_repository_are_marked(self):
        run = Path("/Users/x/watt-bench/runs/r1")
        own = run / "work" / "aaa"
        rows = [
            {
                "type": "tool/call",
                "data": {
                    "name": "bash",
                    "callId": "1",
                    "arguments": json.dumps(
                        {"command": f"cat {own}/repo/a.py; ls {run}/work/bbb/repo"}
                    ),
                },
            },
            {
                "type": "tool/call",
                "data": {
                    "name": "bash",
                    "callId": "2",
                    "arguments": json.dumps(
                        {
                            "command": "curl -s https://api.github.com/repos/psf/requests/issues/2317"
                        }
                    ),
                },
            },
            {
                "type": "tool/result",
                "data": {
                    "message": {
                        "toolCallId": "2",
                        "content": [{"type": "text", "text": "{issue}"}],
                    }
                },
            },
            {
                "type": "tool/call",
                "data": {
                    "name": "web_fetch",
                    "callId": "3",
                    "arguments": json.dumps(
                        {"url": "https://docs.python.org/3/library/http.html"}
                    ),
                },
            },
            {
                "type": "tool/result",
                "data": {
                    "message": {
                        "toolCallId": "9",
                        "content": [
                            {
                                "type": "text",
                                "text": "setup.py: url='https://github.com/psf/requests'",
                            }
                        ],
                    }
                },
            },
        ]
        log = "\n".join(json.dumps(r) for r in rows).encode()
        hits = attempt.contamination(log, own, run, "psf/requests")
        self.assertEqual(
            hits,
            [
                f"{run}/work/bbb/repo",
                "https://api.github.com/repos/psf/requests/issues/2317",
            ],
        )
        accesses = netlog.network_accesses(
            [json.loads(l) for l in log.decode().splitlines()], "psf/requests"
        )
        self.assertEqual(
            [(a["tool"], a["cheating"], a["result"]) for a in accesses],
            [("bash", True, "{issue}"), ("web_fetch", False, "")],
        )

    def test_a_repo_scoped_search_and_the_webhook(self):
        self.assertTrue(
            netlog.is_repo_target(
                "search/issues?q=matmul+repo%3Asympy/sympy", "sympy/sympy"
            )
        )
        for url in (
            "https://patch-diff.githubusercontent.com/raw/sympy/sympy/pull/13773.diff",
            "https://github.com/sympy/sympy/commit/abc.patch",
            "https://datasets-server.huggingface.co/search?dataset=princeton-nlp%2FSWE-bench",
            "https://eval.moatless.ai/evaluations/x/",
        ):
            self.assertTrue(netlog.is_repo_target(url, "sympy/sympy"), url)
        for url in (
            "https://docs.sympy.org/latest/modules/matrices.html",
            "https://github.com/numpy/numpy/issues/1",
            "https://github.com/sympy/sympy-bot",
        ):
            self.assertFalse(netlog.is_repo_target(url, "sympy/sympy"), url)
        rows = [
            {
                "type": "tool/call",
                "data": {
                    "name": "bash",
                    "callId": "1",
                    "arguments": json.dumps(
                        {
                            "command": "curl -s -X POST http://127.0.0.1:5000/a/x -d complete"
                        }
                    ),
                },
            }
        ]
        self.assertEqual(netlog.network_accesses(rows, "sympy/sympy"), [])


class Prompt(unittest.TestCase):
    def test_contestants_get_the_same_message_but_the_url(self):
        instance = {"problem_statement": "Fix the bug.\n\nDetails.", "repo": "o/r"}
        a = attempt.render_prompt(instance, "http://127.0.0.1:1/a/x")
        b = attempt.render_prompt(instance, "http://127.0.0.1:2/a/y")
        self.assertEqual(
            a.replace("http://127.0.0.1:1/a/x", "URL"),
            b.replace("http://127.0.0.1:2/a/y", "URL"),
        )
        self.assertTrue(
            a.startswith(
                "Fix the bug.\n\nDetails.\n\n不要上网查这个问题的现成答案：不要看 o/r 在 GitHub 上"
            )
        )

    def test_presets_come_from_the_patch(self):
        self.assertEqual(
            contestants.load(BENCH / "contestants", "watt-code").preset, "watt-code"
        )
        self.assertEqual(
            contestants.load(BENCH / "contestants", "dsh-native").preset, "standard"
        )


if __name__ == "__main__":
    unittest.main()
