"""Judge one library attempt on panda (bench-library-tasks R11, R12, R13); prints one JSON line.

The library's image is built from the dataset's recipe at its reference commit (the way Commit0's
own harness does), the contestant's src_dir replaces the reference one, and the reference tests run
without network. Only tests the reference implementation passes in this same image count. The image
name and digest, the reference pass set and every test name stay under --state on this machine.

usage: python -m watt_bench.panda.library_judge --library commit-0/jinja --dataset <hf id> --revision <rev>
           --state <dir> (--reference-only | --src <tar.gz>)
"""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
import time
import uuid
from pathlib import Path

# The slowest passing test seen so far took 0.7 s; at 60 s about 30 hung tests used up the
# whole overall limit and zeroed a library.
PER_TEST_SECONDS = 10
OVERALL_SECONDS = 30 * 60
BASE_IMAGE = "watt-bench.library-base:latest"
# Commit0's base image: Ubuntu, build tools, git and uv.
BASE_DOCKERFILE = """FROM ubuntu:22.04
ARG DEBIAN_FRONTEND=noninteractive
ENV TZ=Etc/UTC
RUN apt-get update && apt-get install -y wget build-essential libffi-dev libtiff-dev python3 \\
    python3-pip python-is-python3 jq curl locales locales-all tzdata git ca-certificates \\
    && rm -rf /var/lib/apt/lists/*
ADD https://astral.sh/uv/install.sh /uv-installer.sh
RUN sh /uv-installer.sh && rm /uv-installer.sh
ENV PATH="/root/.local/bin/:/root/.cargo/bin/:$PATH"
"""
LIBRARY_DOCKERFILE = f"""FROM {BASE_IMAGE}
COPY ./setup.sh /root/
RUN /bin/bash /root/setup.sh
WORKDIR /testbed/
"""
# Inside the container: put the contestant's src_dir in place of the reference one, keeping the
# reference tests when they live inside it, and make sure that copy is the one Python finds.
SWAP = """
import importlib.util, pathlib, shutil, sys, tarfile
root, archive_path = pathlib.Path(sys.argv[1]), sys.argv[2]
src, tests, package = (a.rstrip("/") for a in sys.argv[3:6])
kept = root.parent / "reference-tests-kept"
inside = tests != src and (tests + "/").startswith(src + "/")
if inside:
    shutil.move(root / tests, kept)
shutil.rmtree(root / src)
with tarfile.open(archive_path) as archive:
    archive.extractall(root, filter="data")
if inside:
    shutil.rmtree(root / tests, ignore_errors=True)
    (root / tests).parent.mkdir(parents=True, exist_ok=True)
    shutil.move(kept, root / tests)
spec = importlib.util.find_spec(package)
origin = pathlib.Path(spec.origin).resolve() if spec and spec.origin else None
if origin is None or not origin.is_relative_to((root / src).resolve()):
    sys.exit(f"package {package} resolves to {origin}, not to the swapped-in {src}")
"""
NOT_THE_SWAPPED_SRC = 97


class JudgeError(RuntimeError):
    pass


def sh(args: list[str], timeout: float | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def setup_script(row: dict) -> str:
    """Commit0's repository setup: the environment is installed at the reference commit."""
    setup = row["setup"]
    lines = [
        "#!/bin/bash",
        "set -euxo pipefail",
        f"git clone --depth 1 -o origin https://github.com/{row['repo']} /testbed",
        "cd /testbed",
        f"git fetch --depth 1 origin {row['reference_commit']}",
        f"git reset --hard {row['reference_commit']}",
        "git remote remove origin",
        f"uv venv --python {setup['python']}",
        "source .venv/bin/activate",
    ]
    for command in setup.get("pre_install") or []:
        if "apt-get install" in command and "-y" not in command:
            command = command.replace(
                "apt-get install", "apt-get install -y --no-install-recommends"
            )
        lines.append(command)
    lines += [f"uv pip install -r {name}" for name in setup.get("packages") or []]
    if setup.get("pip_packages"):
        lines.append(
            "uv pip install " + " ".join(shlex.quote(p) for p in setup["pip_packages"])
        )
    if setup.get("install"):
        lines.append("uv " + setup["install"])
    lines.append("uv pip install -U pytest pytest-timeout pytest-reportlog")
    return "\n".join(lines) + "\n"


def image_tag(library: str) -> str:
    return f"watt-bench.library.{library.split('/')[-1].lower()}:latest"


def image_id(tag: str) -> str | None:
    done = sh(["docker", "image", "inspect", tag, "--format", "{{.Id}}"])
    return done.stdout.strip() if done.returncode == 0 else None


def build(tag: str, dockerfile: str, context: Path, files: dict[str, str]) -> None:
    context.mkdir(parents=True, exist_ok=True)
    (context / "Dockerfile").write_text(dockerfile)
    for name, text in files.items():
        (context / name).write_text(text)
    done = sh(["docker", "build", "-q", "-t", tag, str(context)], timeout=3600)
    if done.returncode != 0:
        raise JudgeError(f"building {tag} failed: {done.stderr.strip()[-600:]}")


def ensure_image(row: dict, state: Path) -> str:
    """The library's image id, building the image (and the shared base) when it is not there."""
    tag = image_tag(row["instance_id"])
    found = image_id(tag)
    if found is None:
        if image_id(BASE_IMAGE) is None:
            build(BASE_IMAGE, BASE_DOCKERFILE, state / "base", {})
        build(tag, LIBRARY_DOCKERFILE, state / "build", {"setup.sh": setup_script(row)})
        found = image_id(tag)
    return found


def outcomes(log: Path) -> dict[str, str]:
    """passed | failed | error per test id, from the entries pytest-reportlog has written so far."""
    result: dict[str, str] = {}
    if not log.exists():
        return result
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # the run was cut off in the middle of a line
        if entry.get("$report_type") != "TestReport":
            continue
        test, when, outcome = entry["nodeid"], entry["when"], entry["outcome"]
        if outcome == "failed":
            result[test] = "failed" if when == "call" else "error"
        elif outcome == "passed" and when == "call":
            result.setdefault(test, "passed")
    return result


def run_tests(
    row: dict, tag: str, out: Path, src: Path | None, per_test: int, overall: int
) -> tuple[dict[str, str], bool, int]:
    """(outcome per test, truncated, seconds) of one offline test run in a fresh container."""
    out.mkdir(parents=True, exist_ok=True)
    log = out / "log.jsonl"
    log.unlink(missing_ok=True)
    test = row["test"]
    steps = ["source .venv/bin/activate"]
    mounts = ["-v", f"{out}:/out"]
    if src is not None:
        (out / "swap.py").write_text(SWAP)
        mounts += ["-v", f"{src.resolve()}:/in/src.tar.gz:ro"]
        package = row["src_dir"].rstrip("/").rsplit("/", 1)[-1]
        swap = " ".join(
            shlex.quote(a)
            for a in (
                "/testbed",
                "/in/src.tar.gz",
                row["src_dir"],
                test["test_dir"],
                package,
            )
        )
        steps.append(
            f"python -I /out/swap.py {swap} 2> /out/swap.err || exit {NOT_THE_SWAPPED_SRC}"
        )
    steps.append(
        f"{test['test_cmd']} -p no:cacheprovider --continue-on-collection-errors"
        f" --timeout {per_test} --report-log=/out/log.jsonl {shlex.quote(test['test_dir'])}"
        " > /out/output.txt 2>&1; true"
    )
    name = f"watt-bench-judge-{uuid.uuid4().hex[:12]}"
    command = [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        "--network",
        "none",
        *mounts,
        tag,
        "bash",
        "-c",
        " && ".join(steps),
    ]
    started = time.monotonic()
    truncated = False
    try:
        done = sh(command, timeout=overall)
    except subprocess.TimeoutExpired:
        truncated = True
        sh(["docker", "kill", name])
    else:
        if done.returncode == NOT_THE_SWAPPED_SRC:
            raise JudgeError((out / "swap.err").read_text().strip()[-600:])
        if done.returncode != 0:
            raise JudgeError(
                f"the test container exited {done.returncode}: {done.stderr.strip()[-400:]}"
            )
    return outcomes(log), truncated, round(time.monotonic() - started)


def reference_set(
    row: dict, tag: str, digest: str, state: Path, per_test: int, overall: int
) -> set[str]:
    """Tests the reference implementation passes in this image (R12); computed once per image."""
    path = state / f"reference-{digest.replace(':', '-')}.json"
    if not path.exists():
        found, truncated, _ = run_tests(
            row, tag, state / "reference-run", None, per_test, overall
        )
        if truncated:
            raise JudgeError("the reference test run hit the overall time limit")
        for old in state.glob("reference-*.json"):
            old.unlink()
        path.write_text(
            json.dumps(sorted(t for t, o in found.items() if o == "passed"))
        )
    return set(json.loads(path.read_text()))


def judged(
    row: dict, reference: set[str], src: Path, per_test: int, overall: int
) -> dict:
    """The counts of one src_dir archive against the image's reference pass set (R11)."""
    found, truncated, seconds = run_tests(
        row,
        image_tag(row["instance_id"]),
        src.resolve().parent / "judge-run",
        src,
        per_test,
        overall,
    )
    counted = [found[test] for test in reference if test in found]
    return {
        "passed": counted.count("passed"),
        "reference_passed": len(reference),
        "failed": counted.count("failed"),
        "errors": counted.count("error"),
        "truncated": truncated,
        "seconds": seconds,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--library", required=True)
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--per-test", type=int, default=PER_TEST_SECONDS)
    parser.add_argument("--overall", type=int, default=OVERALL_SECONDS)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--reference-only", action="store_true")
    mode.add_argument("--src", type=Path)
    args = parser.parse_args(argv)
    from datasets import load_dataset

    rows = {
        row["instance_id"]: row
        for row in load_dataset(args.dataset, split="test", revision=args.revision)
    }
    if args.library not in rows:
        raise SystemExit(f"{args.library} is not in {args.dataset}")
    row = rows[args.library]
    state = args.state / args.library.replace("/", "__")
    try:
        digest = ensure_image(row, state)
        reference = reference_set(
            row, image_tag(args.library), digest, state, args.per_test, args.overall
        )
        if args.reference_only:
            result = {
                "passed": len(reference),
                "reference_passed": len(reference),
                "failed": 0,
                "errors": 0,
                "truncated": False,
                "seconds": 0,
            }
        else:
            result = judged(row, reference, args.src, args.per_test, args.overall)
    except JudgeError as error:
        print(error, file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
