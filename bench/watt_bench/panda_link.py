"""Running bench code on the judge host: copy watt_bench there and call it with the host's swebench venv.

The host (WATT_BENCH_JUDGE_HOST) and its directory (WATT_BENCH_JUDGE_ROOT) come from machine.py; the
directory holds the venv (bin/python), the swe-bench-tasks clone, and bench runs. See bench/README.md.
"""

from __future__ import annotations

import contextlib
import fcntl
import functools
import re
import shlex
import subprocess
from pathlib import Path

from watt_bench import machine
from watt_bench.machine import JUDGE_HOST as HOST
from watt_bench.machine import JUDGE_ROOT as ROOT
from watt_bench.panda import library_judge as library_judge_script

REPO_NAME = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

VENV_PYTHON = f"~/{ROOT}/bin/python"
TASKS = f"~/{ROOT}/swe-bench-tasks"
LIBRARY_CLONES = f"~/{ROOT}/work/commit0-repos"
LIBRARY_STATE = f"~/{ROOT}/work/library-judge"
PROBLEM_ID = re.compile(r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)?$")
CODE = f"{ROOT}/bench-code"
PACKAGE = Path(__file__).resolve().parent


def reachable() -> bool:
    if not HOST:
        return False
    try:
        return (
            subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", HOST, "true"],
                capture_output=True,
                timeout=15,
            ).returncode
            == 0
        )
    except OSError, subprocess.TimeoutExpired:
        return False


def push_code() -> None:
    subprocess.run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            HOST,
            f"rm -rf {remote_arg('~/' + CODE)} && mkdir -p {remote_arg('~/' + CODE)}",
        ],
        check=True,
    )
    subprocess.run(["scp", "-q", "-r", str(PACKAGE), f"{HOST}:{CODE}/"], check=True)


def remote_arg(arg: str) -> str:
    """One shell word on the judge host; a leading ~/ still means the login home."""
    if arg.startswith("~/"):
        return '"$HOME"/' + shlex.quote(arg[2:])
    return shlex.quote(arg)


def run_module(
    module: str, args: list[str], timeout: float = 3600
) -> subprocess.CompletedProcess:
    command = " ".join(remote_arg(a) for a in args)
    return subprocess.run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            HOST,
            f"cd {remote_arg('~/' + CODE)} && {remote_arg(VENV_PYTHON)} -m {shlex.quote(module)} {command}",
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


@contextlib.contextmanager
def _judge_host_lock():
    """Every run's calls share the judge host's bench-code copy, tasks checkout and images: one at a time
    across processes on this machine."""
    machine.HOME.mkdir(parents=True, exist_ok=True)
    with (machine.HOME / "judge-host.lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _exclusive(function):
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        with _judge_host_lock():
            return function(*args, **kwargs)

    return wrapper


@_exclusive
def make_problem_set(
    repos: list[str], size: int, seed: int, skip: list[str] = ()
) -> dict:
    """Generate a problem set on panda, leaving out the skipped problems; only the stripped JSON comes back."""
    import json

    bad = [repo for repo in repos if not REPO_NAME.match(repo)]
    if bad:
        raise ValueError(f"not a repository name: {bad}")
    push_code()
    done = run_module(
        "watt_bench.panda.make_problem_set",
        [
            "--tasks",
            TASKS,
            "--size",
            str(size),
            "--seed",
            str(seed),
            *[part for i in skip for part in ("--skip", i)],
            *repos,
        ],
    )
    if done.returncode != 0:
        raise RuntimeError(
            done.stderr.strip().splitlines()[-1]
            if done.stderr.strip()
            else "make_problem_set failed"
        )
    return json.loads(done.stdout.strip().splitlines()[-1])


def _json_line(done: subprocess.CompletedProcess, what: str) -> dict:
    import json

    if done.returncode != 0:
        raise RuntimeError(
            done.stderr.strip().splitlines()[-1]
            if done.stderr.strip()
            else f"{what} failed"
        )
    return json.loads(done.stdout.strip().splitlines()[-1])


def _source_args(kind: str) -> list[str]:
    return ["--kind", kind, "--tasks", TASKS, "--work", LIBRARY_CLONES]


@_exclusive
def catalog(kind: str) -> dict:
    """{dataset, dataset_revision, rows}: every problem of one source, stripped fields only."""
    push_code()
    return _json_line(
        run_module("watt_bench.panda.catalog", _source_args(kind)), "catalog"
    )


@_exclusive
def fetch(kind: str, ids: list[str], revision: str) -> dict:
    """{source, instances, unknown}: stripped fields of the chosen problems at one dataset revision."""
    bad = [i for i in ids if not PROBLEM_ID.match(i)]
    if bad:
        raise ValueError(f"not a problem id: {bad}")
    push_code()
    return _json_line(
        run_module(
            "watt_bench.panda.fetch",
            [*_source_args(kind), "--revision", revision, *ids],
        ),
        "fetch",
    )


@_exclusive
def judge(
    problem_set: dict, predictions: Path, run_id: str, contestant: str, instance: str
) -> dict:
    """Official report for one attempt's prediction; runs on the judge host with the recorded revisions."""
    import json

    remote = f"{ROOT}/bench-runs/{run_id}/{contestant}/{instance}"
    subprocess.run(
        ["ssh", "-o", "BatchMode=yes", HOST, f"mkdir -p {remote_arg('~/' + remote)}"],
        check=True,
    )
    subprocess.run(
        ["scp", "-q", str(predictions), f"{HOST}:{remote}/predictions.jsonl"],
        check=True,
    )
    push_code()
    source = problem_set["source"]
    done = run_module(
        "watt_bench.panda.judge",
        [
            "--predictions",
            f"~/{remote}/predictions.jsonl",
            "--dataset",
            source["dataset"],
            "--revision",
            source["dataset_revision"],
            "--tasks",
            TASKS,
            "--tasks-commit",
            source["tasks_commit"],
            "--run-id",
            f"{run_id}-{contestant}-{instance}",
            "--out",
            f"~/{remote}",
        ],
        timeout=6 * 3600,
    )
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip()[-500:] or "judge failed")
    return json.loads(done.stdout)


@_exclusive
def list_repos(skip: list[str] = ()) -> dict:
    """Every repository of the dataset with its problem counts (usable = a parsable recipe, not skipped)."""
    import json

    push_code()
    done = run_module(
        "watt_bench.panda.make_problem_set",
        [
            "--tasks",
            TASKS,
            "--list-repos",
            *[part for i in skip for part in ("--skip", i)],
        ],
    )
    if done.returncode != 0:
        raise RuntimeError(
            done.stderr.strip().splitlines()[-1]
            if done.stderr.strip()
            else "list failed"
        )
    return json.loads(done.stdout.strip().splitlines()[-1])


@_exclusive
def gold_resolved(problem_set: dict, instance: str) -> bool:
    """Whether the problem's own reference fix passes on the judge host; the fix never leaves it."""
    import json
    import time

    push_code()
    source = problem_set["source"]
    # A fresh run id: swebench skips instances it already has logs for under the same id.
    run_id = f"gold-{instance}-{int(time.time())}"
    done = run_module(
        "watt_bench.panda.judge",
        [
            "--dataset",
            source["dataset"],
            "--revision",
            source["dataset_revision"],
            "--tasks",
            TASKS,
            "--tasks-commit",
            source["tasks_commit"],
            "--run-id",
            run_id,
            "--out",
            f"~/{ROOT}/bench-runs/gold/{run_id}",
            "--gold-of",
            instance,
        ],
        timeout=6 * 3600,
    )
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip()[-500:] or "gold check failed")
    return verdict(json.loads(done.stdout), instance)


def verdict(report: dict, instance: str) -> bool:
    """Solved or not, only when the official report says so; infrastructure failures, errors and
    incomplete runs are no verdict (RuntimeError), so they are never kept as an answer."""
    if instance in report.get("resolved_ids", []):
        return True
    if instance in report.get("unresolved_ids", []) or instance in report.get(
        "empty_patch_ids", []
    ):
        return False
    reasons = report.get("failure_reasons", {}).get(instance)
    raise RuntimeError(f"no verdict for {instance} in the official report: {reasons}")


def image_name(instance: str) -> str:
    """The official harness's image for one problem."""
    return (
        f"swebench/sweb.eval.x86_64.{instance.replace('__', '_1776_').lower()}:latest"
    )


@_exclusive
def remove_image(instance: str) -> None:
    """Images are 4-11GB each and rebuilt when needed, so none is kept after a problem is judged."""
    subprocess.run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            HOST,
            f"docker rmi -f {shlex.quote(image_name(instance))}",
        ],
        capture_output=True,
        timeout=600,
    )


@_exclusive
def library_judge(
    problem_set: dict, instance: str, src_tar: Path, run_id: str, contestant: str
) -> dict:
    """Counts for one library attempt (R11): {passed, reference_passed, failed, errors, truncated,
    seconds}. The image is built when missing and its reference pass set computed first (R12)."""
    import json

    if not PROBLEM_ID.match(instance):
        raise ValueError(f"not a problem id: {instance}")
    remote = f"{ROOT}/bench-runs/{run_id}/{contestant}/{instance.replace('/', '__')}"
    subprocess.run(
        ["ssh", "-o", "BatchMode=yes", HOST, f"mkdir -p {remote_arg('~/' + remote)}"],
        check=True,
    )
    subprocess.run(
        ["scp", "-q", str(src_tar), f"{HOST}:{remote}/src.tar.gz"], check=True
    )
    push_code()
    source = problem_set["source"]
    done = run_module(
        "watt_bench.panda.library_judge",
        [
            "--library",
            instance,
            "--dataset",
            source["dataset"],
            "--revision",
            source["dataset_revision"],
            "--state",
            LIBRARY_STATE,
            "--src",
            f"~/{remote}/src.tar.gz",
        ],
        timeout=3 * 3600,
    )
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip()[-500:] or "library judge failed")
    return json.loads(done.stdout.strip().splitlines()[-1])


@_exclusive
def remove_library_image(instance: str) -> None:
    """The library's image goes once every contestant is judged (R13); it is rebuilt when needed."""
    subprocess.run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            HOST,
            f"docker rmi -f {shlex.quote(library_judge_script.image_tag(instance))}",
        ],
        capture_output=True,
        timeout=600,
    )
