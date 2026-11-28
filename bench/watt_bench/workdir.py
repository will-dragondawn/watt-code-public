"""One attempt's working directory: a single-commit repository with the task's venv inside (F4 R9);
for a library problem the commit is new and holds the starting tree without its tests
(bench-library-tasks R8)."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

GITHUB = "https://github.com/"


@dataclass
class Workdir:
    root: Path
    repo: Path
    failed: str | None = None
    # The commit the final tree is compared with, when it is not the problem's base_commit.
    base: str | None = None


def _run(args: list[str], cwd: Path, log: Path, env: dict | None = None) -> None:
    with log.open("a", encoding="utf-8") as out:
        out.write(f"$ {' '.join(args)}\n")
        out.flush()
        done = subprocess.run(
            args, cwd=cwd, stdout=out, stderr=subprocess.STDOUT, env=env
        )
    if done.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:3])} exited {done.returncode}")


def single_commit_repo(url: str, commit: str, repo: Path, log: Path) -> None:
    """Fetch exactly one commit: no remote, no tags, no other history."""
    repo.mkdir(parents=True)
    _run(["git", "init", "-q", "-b", "main"], repo, log)
    _run(["git", "fetch", "-q", "--depth", "1", "--no-tags", url, commit], repo, log)
    _run(["git", "checkout", "-q", "-B", "main", commit], repo, log)
    (repo / ".git" / "FETCH_HEAD").unlink(missing_ok=True)
    _run(["git", "reflog", "expire", "--expire=now", "--all"], repo, log)
    _run(["git", "gc", "-q", "--prune=now"], repo, log)


def exclude_baseline(repo: Path) -> None:
    """Everything untracked now (venv, build output) goes into .git/info/exclude."""
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard", "--directory"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("a", encoding="utf-8") as handle:
        handle.writelines(f"/{line}\n" for line in untracked)


def install_env(env: dict, repo: Path, log: Path) -> None:
    """The task's recipe in a uv venv inside the repository; tracked files go back to base afterwards."""
    venv = repo / ".venv"
    _run(["uv", "venv", "-q", "--seed", "-p", env["python"], str(venv)], repo, log)
    python = str(venv / "bin" / "python")
    if env["pip"]:
        _run(["uv", "pip", "install", "-q", "--python", python, *env["pip"]], repo, log)
    shell_env = {
        **os.environ,
        "VIRTUAL_ENV": str(venv),
        "PATH": f"{venv / 'bin'}:{os.environ['PATH']}",
    }
    shell_env.pop("PYTHONHOME", None)
    _run(["bash", "-euo", "pipefail", "-c", env["install"]], repo, log, shell_env)
    # The recipe's sed edits are part of the official image's setup, not of the task.
    _run(["git", "checkout", "-q", "--", "."], repo, log)


def prepare(instance: dict, root: Path, url: str | None = None) -> Workdir:
    work = Workdir(root=root, repo=root / "repo")
    log = root / "prepare.log"
    root.mkdir(parents=True)
    try:
        single_commit_repo(
            url or f"https://github.com/{instance['repo']}",
            instance["base_commit"],
            work.repo,
            log,
        )
        install_env(instance["env"], work.repo, log)
        exclude_baseline(work.repo)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        work.failed = str(error)
    return work


def starting_repo(url: str, commit: str, test_dir: str, repo: Path, log: Path) -> str:
    """A new repository whose only, parentless commit is the tree of `commit` without test_dir; returns
    that commit. The tree is checked out from a scratch repository that is then deleted, so the test
    files never reach repo and no object of the original history is in it."""
    scratch = repo.parent / "scratch"
    scratch.mkdir(parents=True)
    repo.mkdir(parents=True)
    _run(["git", "init", "-q"], scratch, log)
    _run(["git", "fetch", "-q", "--depth", "1", "--no-tags", url, commit], scratch, log)
    _run(
        [
            "git",
            f"--work-tree={repo}",
            "checkout",
            "-q",
            commit,
            "--",
            ".",
            f":(exclude){test_dir.rstrip('/')}",
        ],
        scratch,
        log,
    )
    shutil.rmtree(scratch)
    _run(["git", "init", "-q", "-b", "main"], repo, log)
    _run(["git", "add", "-A"], repo, log)
    _run(
        [
            "git",
            "-c",
            "user.name=watt-bench",
            "-c",
            "user.email=watt-bench@localhost",
            "commit",
            "-q",
            "-m",
            "Starting repository",
        ],
        repo,
        log,
    )
    return subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def package_origin(repo: Path, package: str) -> str:
    """Where the venv finds the package, without importing it: a starting repository need not import."""
    return subprocess.run(
        [
            str(repo / ".venv" / "bin" / "python"),
            "-I",
            "-c",
            "import importlib.util, sys\n"
            "spec = importlib.util.find_spec(sys.argv[1])\n"
            "print(spec.origin if spec and spec.origin else '')",
            package,
        ],
        cwd=repo.parent,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def prepare_library(instance: dict, root: Path) -> Workdir:
    """R8: export base_commit's tree minus test_dir (e.g. fetch into a scratch repo, git archive),
    git init a fresh repo there and make the only commit; the scratch repo is deleted, so no
    base_commit object, .git/shallow or test blob exists in the workdir. Then venv by recipe,
    exclude baseline; package must resolve inside the repo, else failed = reason."""
    work = Workdir(root=root, repo=root / "repo")
    log = root / "prepare.log"
    root.mkdir(parents=True)
    try:
        work.base = starting_repo(
            GITHUB + instance["repo"],
            instance["base_commit"],
            instance["test_dir"],
            work.repo,
            log,
        )
        install_env(instance["env"], work.repo, log)
        exclude_baseline(work.repo)
        origin = package_origin(work.repo, instance["package"])
        if not origin or not Path(origin).resolve().is_relative_to(work.repo.resolve()):
            work.failed = (
                f"package {instance['package']} resolves to {origin or 'nothing'},"
                " not into the working repository"
            )
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        work.failed = str(error)
    return work
