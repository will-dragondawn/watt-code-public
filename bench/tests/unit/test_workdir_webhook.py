"""F4 AC-1 / AC-2 unit: single-commit working repositories and the webhook end signal."""

import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from watt_bench import webhook, workdir  # noqa: E402


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


class Workdir(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wd-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        up = self.tmp / "upstream"
        up.mkdir()
        git(up, "init", "-q", "-b", "main")
        for n in range(3):
            (up / "f.txt").write_text(f"v{n}\n")
            git(up, "add", "f.txt")
            git(
                up,
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t",
                "commit",
                "-qm",
                f"c{n}",
            )
            git(up, "tag", f"t{n}")
        self.base = git(up, "rev-parse", "HEAD~1")
        self.url = f"file://{up}"

    def test_only_the_base_commit_and_no_remote(self):
        repo = self.tmp / "work" / "repo"
        workdir.single_commit_repo(self.url, self.base, repo, self.tmp / "log")
        self.assertEqual(git(repo, "rev-list", "--all").splitlines(), [self.base])
        self.assertEqual(git(repo, "remote"), "")
        self.assertEqual(git(repo, "tag"), "")
        self.assertEqual((repo / "f.txt").read_text(), "v1\n")

    def test_untracked_files_join_the_exclude_baseline(self):
        repo = self.tmp / "work" / "repo"
        workdir.single_commit_repo(self.url, self.base, repo, self.tmp / "log")
        (repo / ".venv").mkdir()
        (repo / ".venv" / "x").write_text("x")
        (repo / "pkg.egg-info").mkdir()
        (repo / "pkg.egg-info" / "y").write_text("y")
        workdir.exclude_baseline(repo)
        self.assertEqual(git(repo, "status", "--porcelain"), "")
        (repo / "new.py").write_text("z")
        self.assertEqual(git(repo, "status", "--porcelain"), "?? new.py")

    def test_a_failed_fetch_marks_the_workdir_failed(self):
        work = workdir.prepare(
            {"repo": "o/r", "base_commit": "0" * 40, "env": {}},
            self.tmp / "w2",
            url=self.url,
        )
        self.assertIsNotNone(work.failed)


class Hook(unittest.TestCase):
    def post(self, url: str, body: str) -> int:
        try:
            return urllib.request.urlopen(
                urllib.request.Request(url, data=body.encode(), method="POST")
            ).status
        except urllib.error.HTTPError as error:
            error.close()
            return error.code

    def test_first_valid_call_wins_and_later_ones_are_recorded(self):
        hook = webhook.Hook()
        self.addCleanup(hook.close)
        self.assertEqual(self.post(hook.url, "done!"), 400)
        self.assertEqual(
            self.post(hook.url.rsplit("/", 1)[0] + "/wrong", "complete"), 404
        )
        self.assertEqual(self.post(hook.url, "give_up"), 204)
        self.assertEqual(self.post(hook.url, "complete"), 204)
        first = hook.wait_first(webhook.now_ms() + 1000)
        self.assertEqual(first["outcome"], "give_up")
        self.assertEqual(
            [c["outcome"] for c in hook.calls], ["done!", "give_up", "complete"]
        )

    def test_no_call_before_the_deadline_is_a_timeout(self):
        hook = webhook.Hook()
        self.addCleanup(hook.close)
        started = time.monotonic()
        self.assertIsNone(hook.wait_first(webhook.now_ms() + 300))
        self.assertGreaterEqual(time.monotonic() - started, 0.25)


if __name__ == "__main__":
    unittest.main()
