"""List every problem of one source on panda (bench-library-tasks R4); prints one JSON line.

Runs with panda's swebench venv. Only stripped fields are printed: no reference commit, gold patch,
test patch or test list leaves this machine.

usage: python -m watt_bench.panda.catalog --kind commit0 --work <clone cache>
       python -m watt_bench.panda.catalog --kind swe-bench-lite --tasks <swe-bench-tasks>
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from watt_bench.panda import make_problem_set as lite

COMMIT0 = "wentingzhao/commit0_combined"
SPEC_DIRS = ("docs/", "doc/")


def tree(repo: str, commit: str, work: Path) -> list[str]:
    """Every path of one commit, from a blobless clone kept under work."""
    clone = work / repo.replace("/", "__")
    if not clone.exists():
        subprocess.run(["git", "init", "-q", "--bare", str(clone)], check=True)
    git = ["git", "-C", str(clone)]
    if subprocess.run([*git, "cat-file", "-e", commit], capture_output=True).returncode:
        subprocess.run(
            [
                *git,
                "fetch",
                "-q",
                "--depth",
                "1",
                "--no-tags",
                "--filter=blob:none",
                f"https://github.com/{repo}",
                commit,
            ],
            check=True,
            capture_output=True,
        )
    return subprocess.run(
        [*git, "ls-tree", "-r", "--name-only", commit],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()


def library(row: dict, paths: list[str]) -> tuple[dict, list[str]]:
    """(stripped instance, specification files) of one Commit0 row, or ValueError when it cannot be a problem."""
    src = row["src_dir"].rstrip("/")
    if f"{src}/__init__.py" not in paths:
        raise ValueError(f"{row['src_dir']} is not one importable package")
    spec_dir = next((d for d in SPEC_DIRS if any(p.startswith(d) for p in paths)), None)
    if spec_dir is None:
        raise ValueError("no docs/ or doc/ directory to serve as the specification")
    setup = row["setup"]
    if not (setup.get("install") or "").startswith("pip"):
        raise ValueError(f"unsupported install command {setup.get('install')!r}")
    pip = [arg for name in setup.get("packages") or [] for arg in ("-r", name)]
    instance = {
        "id": row["instance_id"],
        "repo": row["repo"],
        "original_repo": row["original_repo"],
        "package": src.rsplit("/", 1)[-1],
        "base_commit": row["base_commit"],
        "src_dir": row["src_dir"],
        "test_dir": row["test"]["test_dir"],
        "spec_dir": spec_dir,
        "env": {
            "python": str(setup["python"]),
            "pip": pip + list(setup.get("pip_packages") or []),
            "install": setup["install"],
        },
    }
    return instance, [p for p in paths if p.startswith(spec_dir)]


def commit0(revision: str | None, work: Path) -> tuple[dict, dict, list[dict]]:
    from datasets import load_dataset

    revision = revision or lite.hub_revision(COMMIT0)
    instances, rows = {}, []
    for row in load_dataset(COMMIT0, split="test", revision=revision):
        try:
            instance, spec_files = library(
                row, tree(row["repo"], row["base_commit"], work)
            )
        except (ValueError, subprocess.CalledProcessError) as error:
            print(f"left out {row['instance_id']}: {error}", file=sys.stderr)
            continue
        instances[instance["id"]] = instance
        rows.append(
            {
                "id": instance["id"],
                "repo": instance["repo"],
                "original_repo": instance["original_repo"],
                "src_dir": instance["src_dir"],
                "spec_files": spec_files,
            }
        )
    return {"dataset": COMMIT0, "dataset_revision": revision}, instances, rows


def swe_bench_lite(revision: str | None, tasks: Path) -> tuple[dict, dict, list[dict]]:
    from datasets import load_dataset

    revision = revision or lite.hub_revision(lite.DATASET)
    verified_revision = lite.hub_revision(lite.VERIFIED)
    tasks_commit = subprocess.run(
        ["git", "-C", str(tasks), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    verified = {
        row["instance_id"]: lite.VERIFIED_BANDS[row["difficulty"]]
        for row in load_dataset(lite.VERIFIED, split="test", revision=verified_revision)
        if row.get("difficulty") in lite.VERIFIED_BANDS
    }
    instances, rows = {}, []
    for row in load_dataset(lite.DATASET, split="test", revision=revision):
        instance_id = row["instance_id"]
        try:
            env = lite.parse_env(
                (tasks / "tasks" / instance_id / "Dockerfile").read_text()
            )
        except (OSError, ValueError) as error:
            print(f"left out {instance_id}: {error}", file=sys.stderr)
            continue
        instances[instance_id] = {
            "id": instance_id,
            "repo": row["repo"],
            "base_commit": row["base_commit"],
            "problem_statement": row["problem_statement"],
            "difficulty": verified.get(instance_id) or lite.band_for(row["patch"]),
            "difficulty_source": "verified"
            if instance_id in verified
            else "patch_lines",
            "env": env,
        }
        rows.append(
            {
                "id": instance_id,
                "repo": row["repo"],
                "problem_statement": row["problem_statement"],
            }
        )
    source = {
        "dataset": lite.DATASET,
        "dataset_revision": revision,
        "verified_revision": verified_revision,
        "tasks_commit": tasks_commit,
    }
    return source, instances, rows


def problems(
    kind: str, revision: str | None, tasks: Path | None, work: Path | None
) -> tuple[dict, dict, list[dict]]:
    """(source fields, stripped instance by id, catalog rows); revision None = the dataset's current one."""
    if kind == "commit0":
        work.mkdir(parents=True, exist_ok=True)
        return commit0(revision, work)
    if kind == "swe-bench-lite":
        return swe_bench_lite(revision, tasks)
    raise SystemExit(f"unknown source kind {kind!r}")


def arguments(description: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--kind", required=True)
    parser.add_argument("--tasks", type=Path)
    parser.add_argument("--work", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = arguments(__doc__.splitlines()[0]).parse_args(argv)
    source, _, rows = problems(args.kind, None, args.tasks, args.work)
    sys.stdout.write(
        json.dumps(
            {
                "dataset": source["dataset"],
                "dataset_revision": source["dataset_revision"],
                "rows": sorted(rows, key=lambda row: row["id"]),
            },
            ensure_ascii=False,
        )
        + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
