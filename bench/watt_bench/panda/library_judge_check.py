"""Acceptance check of the library judge on panda (bench-library-tasks AC-3); prints one JSON line.

Makes src_dir archives the Mac must never hold (they contain the reference implementation) and
judges each: the reference itself, the starting repository, the reference with every second
function of one module emptied (it raises NotImplementedError; whole modules cannot go, the package
would no longer import), and the reference with one function turned into an endless loop (once with
only a per-test limit to hit, once with a short overall limit).

usage: python -m watt_bench.panda.library_judge_check --library commit-0/jinja --dataset <hf id>
           --revision <rev> --state <dir> --work <dir> --empty-half-of <file>
           --loop-one <file>:<function> --loop-all <file>:<function>
"""

from __future__ import annotations

import argparse
import ast
import json
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

from watt_bench.panda import library_judge as judge

FAST_PER_TEST = 3
SHORT_OVERALL = 45


def pack(directory: Path, src: str, archive: Path) -> Path:
    with tarfile.open(archive, "w:gz") as out:
        out.add(directory / src, arcname=src)
    return archive


def replace_body(path: Path, node: ast.AST, statements: list[str]) -> None:
    lines = path.read_text().splitlines()
    indent = " " * node.body[0].col_offset
    lines[node.body[0].lineno - 1 : node.end_lineno] = [indent + s for s in statements]
    path.write_text("\n".join(lines) + "\n")


def endless(path: Path, qualified: str) -> None:
    """Replace one function's body with a loop that never ends."""
    node: ast.AST = ast.parse(path.read_text())
    for name in qualified.split("."):
        node = next(
            child
            for child in ast.iter_child_nodes(node)
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and child.name == name
        )
    replace_body(path, node, ["while True:", "    pass"])


def empty_half(path: Path) -> int:
    """Make every second top-level function of a module raise; how many were emptied."""
    functions = [
        node
        for node in ast.parse(path.read_text()).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    # From the bottom up, so earlier line numbers stay valid.
    for node in reversed(functions[::2]):
        replace_body(path, node, ["raise NotImplementedError"])
    return len(functions[::2])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in (
        "library",
        "dataset",
        "revision",
        "empty-half-of",
        "loop-one",
        "loop-all",
    ):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args(argv)
    from datasets import load_dataset

    row = next(
        r
        for r in load_dataset(args.dataset, split="test", revision=args.revision)
        if r["instance_id"] == args.library
    )
    src = row["src_dir"].rstrip("/")
    state = args.state / args.library.replace("/", "__")
    work = args.work
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    tag = judge.image_tag(args.library)
    digest = judge.ensure_image(row, state)
    reference = judge.reference_set(
        row, tag, digest, state, judge.PER_TEST_SECONDS, judge.OVERALL_SECONDS
    )

    def tree(name: str) -> Path:
        """A fresh copy of the reference src_dir, taken from the image."""
        target = work / name
        target.mkdir()
        packed = subprocess.run(
            ["docker", "run", "--rm", tag, "tar", "-cf", "-", "-C", "/testbed", src],
            capture_output=True,
            check=True,
        ).stdout
        subprocess.run(["tar", "-xf", "-", "-C", str(target)], input=packed, check=True)
        return target

    start = work / "start"
    start.mkdir()
    subprocess.run(["git", "init", "-q", str(start)], check=True)
    subprocess.run(
        ["git", "-C", str(start), "fetch", "-q", "--depth", "1",
         f"https://github.com/{row['repo']}", row["base_commit"]],
        check=True,
    )  # fmt: skip
    subprocess.run(
        ["git", "-C", str(start), "checkout", "-q", "FETCH_HEAD"], check=True
    )

    half = tree("half")
    if empty_half(half / args.empty_half_of) == 0:
        raise SystemExit(f"{args.empty_half_of} has no top-level function to empty")
    one, every = tree("loop-one"), tree("loop-all")
    for target, spec in ((one, args.loop_one), (every, args.loop_all)):
        file, _, function = spec.partition(":")
        endless(target / file, function)

    def run(name: str, directory: Path, per_test: int, overall: int) -> dict:
        folder = work / f"judge-{name}"
        folder.mkdir()
        return judge.judged(
            row,
            reference,
            pack(directory, src, folder / "src.tar.gz"),
            per_test,
            overall,
        )

    limits = (judge.PER_TEST_SECONDS, judge.OVERALL_SECONDS)
    results = {
        "reference": run("reference", tree("reference"), *limits),
        "start": run("start", start, *limits),
        "half": run("half", half, *limits),
        "loop_one": run("loop-one", one, FAST_PER_TEST, judge.OVERALL_SECONDS),
        "loop_all": run("loop-all", every, FAST_PER_TEST, SHORT_OVERALL),
    }
    shutil.rmtree(work, ignore_errors=True)
    sys.stdout.write(json.dumps(results) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
