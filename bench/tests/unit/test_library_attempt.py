"""bench-library-tasks AC-2, AC-4 unit: the library working repository, the opening message, src_dir collection."""

import gzip
import io
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from watt_bench import attempt, workdir  # noqa: E402

IDENTITY = ("-c", "user.name=t", "-c", "user.email=t@t")


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=check, capture_output=True, text=True
    )


def instance(**changes) -> dict:
    return {
        "id": "commit-0/lib",
        "repo": "commit-0/lib",
        "original_repo": "upstream/lib",
        "package": "lib",
        "base_commit": "",
        "src_dir": "src/lib/",
        "test_dir": "tests/",
        "spec_dir": "docs/",
        "env": {"python": "3.10", "pip": [], "install": "pip install -e ."},
        **changes,
    }


class Upstream(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lib-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        up = self.tmp / "commit-0" / "lib"
        (up / "src" / "lib").mkdir(parents=True)
        (up / "tests").mkdir()
        (up / "docs").mkdir()
        git(up, "init", "-q", "-b", "main")
        (up / "src" / "lib" / "__init__.py").write_text("def f():\n    return 1\n")
        (up / "tests" / "test_lib.py").write_text("def test_secret_case(): pass\n")
        git(up, "add", "-A")
        git(up, *IDENTITY, "commit", "-qm", "reference")
        self.reference = git(up, "rev-parse", "HEAD").stdout.strip()
        (up / "src" / "lib" / "__init__.py").write_text("def f():\n    pass\n")
        (up / "docs" / "index.rst").write_text("lib\n")
        # An archive export would drop this path; the working repository must keep it.
        (up / ".gitattributes").write_text("docs export-ignore\n")
        git(up, "add", "-A")
        git(up, *IDENTITY, "commit", "-qm", "Commit 0")
        self.base = git(up, "rev-parse", "HEAD").stdout.strip()
        patch = mock.patch.object(workdir, "GITHUB", f"file://{self.tmp}/")
        patch.start()
        self.addCleanup(patch.stop)

    def prepare(self, origin: str | None = None, **changes) -> workdir.Workdir:
        root = self.tmp / "work"
        with (
            mock.patch.object(workdir, "install_env") as install,
            mock.patch.object(
                workdir,
                "package_origin",
                lambda repo, package: (
                    str(repo / "src" / "lib" / "__init__.py")
                    if origin is None
                    else origin
                ),
            ),
        ):
            work = workdir.prepare_library(
                instance(base_commit=self.base, **changes), root
            )
        self.installed = install.call_count
        return work


class WorkingRepository(Upstream):
    def test_one_parentless_commit_without_tests_or_the_original_objects(self):
        work = self.prepare()
        self.assertIsNone(work.failed)
        self.assertEqual(
            git(work.repo, "rev-list", "--all").stdout.split(), [work.base]
        )
        self.assertEqual(
            git(work.repo, "rev-list", "--parents", "-1", "HEAD").stdout.split(),
            [work.base],
        )
        for commit in (self.base, self.reference):
            self.assertNotEqual(
                git(work.repo, "cat-file", "-e", commit, check=False).returncode, 0
            )
        self.assertFalse((work.repo / ".git" / "shallow").exists())
        self.assertFalse((work.repo / "tests").exists())
        self.assertFalse((work.root / "scratch").exists())
        self.assertEqual(git(work.repo, "remote").stdout, "")
        self.assertTrue((work.repo / "docs" / "index.rst").is_file())
        self.assertEqual(
            (work.repo / "src" / "lib" / "__init__.py").read_text(),
            "def f():\n    pass\n",
        )
        blobs = git(
            work.repo, "cat-file", "--batch-all-objects", "--batch-check"
        ).stdout
        test_blob = git(
            self.tmp / "commit-0" / "lib", "rev-parse", f"{self.base}:tests/test_lib.py"
        ).stdout.strip()
        self.assertNotIn(test_blob, blobs)
        self.assertEqual(self.installed, 1)

    def test_tests_inside_the_source_directory_are_left_out_too(self):
        work = self.prepare(test_dir="src/lib")
        self.assertFalse((work.repo / "src" / "lib").exists())

    def test_a_package_outside_the_repository_fails_the_preparation(self):
        outside = "/opt/elsewhere/site-packages/lib/__init__.py"
        self.assertIn("resolves to " + outside, self.prepare(origin=outside).failed)
        shutil.rmtree(self.tmp / "work")
        self.assertIn("resolves to nothing", self.prepare(origin="").failed)

    def test_a_commit_that_cannot_be_fetched_fails_the_preparation(self):
        work = workdir.prepare_library(
            instance(base_commit="0" * 40), self.tmp / "work"
        )
        self.assertIn("git fetch", work.failed)


class Collection(Upstream):
    def test_src_dir_is_packed_without_caches_and_the_diff_is_against_the_new_commit(
        self,
    ):
        work = self.prepare()
        src = work.repo / "src" / "lib"
        (src / "__init__.py").write_text("def f():\n    return 2\n")
        git(work.repo, *IDENTITY, "commit", "-qam", "the contestant commits")
        (src / "extra.py").write_text("X = 1\n")
        (src / "__pycache__").mkdir()
        (src / "__pycache__" / "extra.cpython-310.pyc").write_bytes(b"\0")
        packed = attempt.collect_src(work.repo, "src/lib/")
        with tarfile.open(fileobj=io.BytesIO(packed)) as archive:
            names = sorted(archive.getnames())
            body = archive.extractfile("src/lib/__init__.py").read()
        self.assertEqual(names, ["src/lib", "src/lib/__init__.py", "src/lib/extra.py"])
        self.assertEqual(body, b"def f():\n    return 2\n")
        diff = attempt.collect_patch(work.repo, work.base).decode()
        self.assertIn("+    return 2", diff)
        self.assertIn("extra.py", diff)

    def test_a_deleted_src_dir_gives_an_empty_archive(self):
        work = self.prepare()
        shutil.rmtree(work.repo / "src")
        with tarfile.open(
            fileobj=io.BytesIO(attempt.collect_src(work.repo, "src/lib/"))
        ) as archive:
            self.assertEqual(archive.getnames(), [])
        self.assertTrue(gzip.decompress(attempt.collect_src(work.repo, "src/lib/")))


class OpeningMessage(unittest.TestCase):
    def test_identical_except_the_webhook_address_and_says_what_r9_lists(self):
        first = attempt.render_prompt(instance(), "http://127.0.0.1:1/a/one")
        second = attempt.render_prompt(instance(), "http://127.0.0.1:2/a/two")
        self.assertEqual(
            first.replace("http://127.0.0.1:1/a/one", "URL"),
            second.replace("http://127.0.0.1:2/a/two", "URL"),
        )
        for part in (
            "这是一场考试",
            "src/lib/",
            "规格在 docs/ 目录",
            "测试已经隐藏",
            "自己写测试",
            "不要上网查答案",
            "upstream/lib 的代码、仓库、发布包",
            "不要翻这台机器上的历史：其他会话、以前的尝试",
            "不要看别人的答案：其他参赛者的目录",
            "任何地方的 lib 代码和缓存",
            "没有人能回答问题",
            "-d complete",
            "-d give_up",
        ):
            self.assertIn(part, first)

    def test_swe_problems_keep_their_message(self):
        text = attempt.render_prompt(
            {"id": "o__r-1", "repo": "o/r", "problem_statement": "It crashes."}, "URL"
        )
        self.assertTrue(text.startswith("It crashes.\n"))
        self.assertNotIn("考试", text)


if __name__ == "__main__":
    unittest.main()
