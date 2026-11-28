"""AC-1 rejection check on panda: search a packed copy of the Mac side for answers.

usage: python -m watt_bench.panda.leak_scan [--state <library judge state>] <unpacked dir> <problem set json>...
Looks for the forbidden keys and, for every instance in the given problem
sets, distinctive added lines of its gold patch and test patch. Exit 1 on any hit.

For a library problem set (bench-library-tasks AC-2) the answers are the reference commit, searched
in every file, and the names of the reference tests (from the judge's reference pass sets under
--state), searched in the bench's own records only: problem sets, the catalog cache, attempt.json
and judge output. A contestant's code and session log may hold the same names honestly (its own
tests; a library function called test_odd).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from watt_bench.problem_sets import FORBIDDEN_KEYS, kind_of

MIN_SIGNATURE = (
    40  # shorter added lines (e.g. `with pytest.raises(ValueError):`) are too generic
)


def signatures(patch: str) -> list[str]:
    return [
        line[1:].strip()
        for line in patch.splitlines()
        if line.startswith("+")
        and not line.startswith("+++")
        and len(line[1:].strip()) >= MIN_SIGNATURE
    ]


def test_names(state: Path, library: str) -> set[str]:
    """Function names of the tests the reference passes, from the judge's stored pass sets."""
    names = set()
    for path in (state / library.replace("/", "__")).glob("reference-*.json"):
        for test in json.loads(path.read_text()):
            names.add(test.split("::")[-1].split("[")[0])
    return names


RECORD_FILES = ("attempt.json", "judge.json", "judge-report.json", "judge-error.txt")


def is_record(path: Path, root: Path) -> bool:
    """What the bench itself wrote about library problems and their scores. Another source's
    catalog is not one: SWE-bench issue texts mention test names of their own."""
    top = path.relative_to(root).parts[0]
    if top == "cache":
        return path.name.startswith("catalog-commit0-")
    return top == "problem-sets" or path.name in RECORD_FILES


def scan(root: Path, everywhere: list[str], in_records: list[str]) -> list[str]:
    """`<file>: <needle>` for every needle found in a text file under root."""
    hits = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        data = path.read_bytes()
        if b"\0" in data[:8192]:
            continue  # binary (models, archives): not where an answer would be written as text
        text = data.decode("utf-8", "replace")
        needles = everywhere + (in_records if is_record(path, root) else [])
        hits.extend(
            f"{path.relative_to(root)}: {needle[:60]}"
            for needle in needles
            if needle in text
        )
    return hits


def main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    state = None
    if args[0] == "--state":
        state, args = Path(args[1]).expanduser(), args[2:]
    root, sets = Path(args[0]), [json.loads(Path(p).read_text()) for p in args[1:]]
    from datasets import load_dataset

    wanted: dict[str, list[str]] = {}
    in_records: list[str] = []
    for problem_set in sets:
        source = problem_set["source"]
        rows = {
            r["instance_id"]: r
            for r in load_dataset(
                source["dataset"], split="test", revision=source["dataset_revision"]
            )
        }
        for instance in problem_set["instances"]:
            row = rows[instance["id"]]
            if kind_of(problem_set) == "commit0":
                wanted[instance["id"]] = [row["reference_commit"]]
                found = test_names(state, instance["id"]) if state else set()
                if not found:
                    raise SystemExit(
                        f"no reference pass set for {instance['id']} under --state: judge it first"
                    )
                in_records.extend(sorted(found))
            else:
                wanted[instance["id"]] = signatures(row["patch"]) + signatures(
                    row["test_patch"]
                )
    needles = [f'"{key}":' for key in sorted(FORBIDDEN_KEYS)] + [
        s for sig in wanted.values() for s in sig
    ]
    hits = scan(root, needles, in_records)
    print(
        json.dumps(
            {
                "files": sum(1 for p in root.rglob("*") if p.is_file()),
                "needles": len(needles) + len(in_records),
                "hits": hits,
            }
        )
    )
    return 1 if hits else 0


if __name__ == "__main__":
    raise SystemExit(main())
