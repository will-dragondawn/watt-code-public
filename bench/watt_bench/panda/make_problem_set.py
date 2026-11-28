"""Build a problem set on panda (R1, R3); prints the sealed JSON on stdout.

Runs with panda's swebench venv (`datasets`, `huggingface_hub`). Reads the raw
SWE-bench Lite rows, the Verified difficulty labels and each task's
Dockerfile in the swe-bench-tasks clone, and keeps only the stripped fields:
no gold patch, test patch, test lists or eval script leave this machine.

usage: python -m watt_bench.panda.make_problem_set --tasks <swe-bench-tasks> --size 20 --seed 42 owner/repo ...
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from watt_bench.problem_sets import allocate, seal

DATASET = "SWE-bench/SWE-bench_Lite"
VERIFIED = "SWE-bench/SWE-bench_Verified"
# Gold-patch changed lines (added + removed) at or below these bounds are small / medium; above is large.
PATCH_LINE_BINS = (6, 20)
VERIFIED_BANDS = {
    "<15 min fix": "small",
    "15 min - 1 hour": "medium",
    "1-4 hours": "large",
    ">4 hours": "large",
}


def changed_lines(patch: str) -> int:
    return sum(
        1
        for line in patch.splitlines()
        if line[:1] in "+-" and not line.startswith(("+++", "---"))
    )


def band_for(patch: str) -> str:
    lines = changed_lines(patch)
    return (
        "small"
        if lines <= PATCH_LINE_BINS[0]
        else "medium"
        if lines <= PATCH_LINE_BINS[1]
        else "large"
    )


def _heredoc(text: str, marker: str) -> str:
    match = re.search(rf"<<'?{marker}'?\n(.*?)\n{marker}\n", text, re.S)
    return match.group(1) if match else ""


def parse_env(dockerfile: str) -> dict:
    """{python, pip, install} from one task's official Dockerfile, or ValueError."""
    python = None
    pip: list[str] = []
    yml = re.search(
        r"cat <<'(EOF_\w+)' > /root/environment.yml\n(.*?)\n\1\n", dockerfile, re.S
    )
    if yml:
        in_pip = False
        for raw in yml.group(2).splitlines():
            line = raw.strip()
            if line == "- pip:":
                in_pip = True
                continue
            if not line.startswith("- "):
                in_pip = False if not raw.startswith("      ") else in_pip
                continue
            item = line[2:].strip()
            if in_pip and raw.startswith("      "):
                pip.append(item)
                continue
            in_pip = False
            parts = item.split("=")
            if parts[0] == "python" and len(parts) >= 2:
                python = parts[1]
            elif len(parts) == 3 and parts[2].startswith("py"):
                # Conda builds tagged py*/pyh* are Python packages; system libraries are not.
                pip.append(f"{parts[0]}=={parts[1]}")
    else:
        create = re.search(r"conda create -n testbed (.*?) -y", dockerfile)
        if create:
            for token in create.group(1).split():
                if token.startswith("python="):
                    python = token.split("=", 1)[1]
                elif "=" in token or re.match(r"^[A-Za-z]", token):
                    pip.append(
                        token.replace("=", "==", 1)
                        if "==" not in token and "=" in token
                        else token
                    )
        requirements = re.search(
            r"cat <<'(EOF_\w+)' > \$HOME/requirements.txt\n(.*?)\n\1\n",
            dockerfile,
            re.S,
        )
        if requirements:
            pip.extend(
                line.strip()
                for line in requirements.group(2).splitlines()
                if line.strip() and not line.startswith("#")
            )
    if python is None:
        raise ValueError("no Python version in the Dockerfile")
    section = re.search(
        r'echo "Current environment: \$CONDA_DEFAULT_ENV"\n(.*?)\n# Configure git',
        dockerfile,
        re.S,
    )
    if section is None:
        raise ValueError("no install section in the Dockerfile")
    install = [
        line
        for line in section.group(1).splitlines()
        if line.strip() and line.strip() != "cd /testbed" and "apt-get" not in line
    ]
    return {"python": python, "pip": pip, "install": "\n".join(install)}


def hub_revision(repo_id: str) -> str:
    from huggingface_hub import HfApi

    return HfApi().dataset_info(repo_id).sha


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tasks", type=Path, required=True)
    parser.add_argument("--size", type=int)
    parser.add_argument("--seed", type=int)
    parser.add_argument(
        "--list-repos",
        action="store_true",
        help="print every repository with its problem counts instead of sampling",
    )
    parser.add_argument(
        "--skip",
        action="append",
        default=[],
        help="instance@tasks_commit whose reference fix does not pass; never sampled on that commit",
    )
    parser.add_argument("repos", nargs="*")
    args = parser.parse_args(argv)
    from datasets import load_dataset

    dataset_revision = hub_revision(DATASET)
    verified_revision = hub_revision(VERIFIED)
    tasks_commit = subprocess.run(
        ["git", "-C", str(args.tasks), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    rows = {
        row["instance_id"]: row
        for row in load_dataset(DATASET, split="test", revision=dataset_revision)
    }
    verified = {
        row["instance_id"]: VERIFIED_BANDS[row["difficulty"]]
        for row in load_dataset(VERIFIED, split="test", revision=verified_revision)
        if row.get("difficulty") in VERIFIED_BANDS
    }
    repos = (
        sorted({row["repo"] for row in rows.values()})
        if args.list_repos
        else args.repos
    )
    pool: dict[str, dict[str, list[str]]] = {repo: {} for repo in repos}
    envs: dict[str, dict] = {}
    for instance_id, row in rows.items():
        if row["repo"] not in pool or f"{instance_id}@{tasks_commit}" in args.skip:
            continue
        try:
            envs[instance_id] = parse_env(
                (args.tasks / "tasks" / instance_id / "Dockerfile").read_text()
            )
        except (OSError, ValueError) as error:
            print(f"left out {instance_id}: {error}", file=sys.stderr)
            continue
        band = verified.get(instance_id) or band_for(row["patch"])
        pool[row["repo"]].setdefault(band, []).append(instance_id)
    if args.list_repos:
        counts = {}
        for row in rows.values():
            counts[row["repo"]] = counts.get(row["repo"], 0) + 1
        sys.stdout.write(
            json.dumps(
                {
                    "dataset": DATASET,
                    "dataset_revision": dataset_revision,
                    "tasks_commit": tasks_commit,
                    "repos": [
                        {
                            "repo": repo,
                            "problems": counts[repo],
                            "usable": sum(map(len, pool[repo].values())),
                            "bands": {
                                band: len(ids)
                                for band, ids in sorted(pool[repo].items())
                            },
                        }
                        for repo in repos
                    ],
                }
            )
            + "\n"
        )
        return 0
    if not args.repos or args.size is None or args.seed is None:
        parser.error("--size, --seed and at least one repository are required")
    skipped = sorted(
        s.split("@")[0] for s in set(args.skip) if s.endswith(f"@{tasks_commit}")
    )
    missing = [repo for repo, bands in pool.items() if not bands]
    if missing:
        raise SystemExit(f"no usable problems for {missing}")
    instances = []
    for instance_id in allocate(pool, args.size, args.seed):
        row = rows[instance_id]
        instances.append(
            {
                "id": instance_id,
                "repo": row["repo"],
                "base_commit": row["base_commit"],
                "problem_statement": row["problem_statement"],
                "difficulty": verified.get(instance_id) or band_for(row["patch"]),
                "difficulty_source": "verified"
                if instance_id in verified
                else "patch_lines",
                "env": envs[instance_id],
            }
        )
    record = seal(
        {
            "v": 1,
            "source": {
                "dataset": DATASET,
                "dataset_revision": dataset_revision,
                "verified_revision": verified_revision,
                "tasks_commit": tasks_commit,
                "repos": list(args.repos),
                "size": args.size,
                "seed": args.seed,
                "patch_line_bins": list(PATCH_LINE_BINS),
                # Only present when something was skipped, so earlier sets keep their ids.
                **({"skipped": skipped} if skipped else {}),
            },
            "instances": instances,
        }
    )
    sys.stdout.write(json.dumps(record, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
