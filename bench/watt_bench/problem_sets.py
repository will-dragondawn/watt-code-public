"""Problem sets: the quota rule (F4 R1), canonical hashing and strict loading (F4 R2, R3), and
hand-picked v2 sets with a name, a parent and a source kind (bench-library-tasks R1, R3, R5, R7).

Standard library only: panda's scripts import this same module.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path

VERSIONS = (1, 2)
KINDS = ("swe-bench-lite", "commit0")
NAME_MAX = 80
DIRECTORY = Path(__file__).resolve().parents[1] / "problem-sets"
DIFFICULTIES = ("small", "medium", "large")
FORBIDDEN_KEYS = frozenset(
    {
        "test_patch",
        "patch",
        "FAIL_TO_PASS",
        "PASS_TO_PASS",
        "eval_script",
        "reference_commit",
    }
)
_TOP_KEYS = {"v", "id", "sha256", "source", "instances"}
_TOP_KEYS_V2 = _TOP_KEYS | {"name", "parent"}
_SOURCE_KEYS_V2 = {
    "swe-bench-lite": {
        "kind",
        "dataset",
        "dataset_revision",
        "verified_revision",
        "tasks_commit",
    },
    "commit0": {"kind", "dataset", "dataset_revision"},
}
_LIBRARY_KEYS = {
    "id",
    "repo",
    "original_repo",
    "package",
    "base_commit",
    "src_dir",
    "test_dir",
    "spec_dir",
    "env",
}
_SOURCE_KEYS = {
    "dataset",
    "dataset_revision",
    "verified_revision",
    "tasks_commit",
    "repos",
    "size",
    "seed",
    "patch_line_bins",
}
_INSTANCE_KEYS = {
    "id",
    "repo",
    "base_commit",
    "problem_statement",
    "difficulty",
    "difficulty_source",
    "env",
}
_ENV_KEYS = {"python", "pip", "install"}


class ProblemSetError(ValueError):
    """A problem set that must not be used, or a request that cannot make one."""

    def __init__(self, message: str, unknown_ids: list[str] = ()) -> None:
        super().__init__(message)
        self.unknown_ids = list(unknown_ids)


def kind_of(record: dict) -> str:
    """A v1 set is always SWE-bench Lite; a v2 set names its source."""
    return record["source"].get("kind", "swe-bench-lite")


def largest_remainder(weights: dict[str, int], total: int) -> dict[str, int]:
    """Split total in proportion to weights; leftovers go by largest remainder, ties by key."""
    whole = sum(weights.values())
    if whole <= 0:
        raise ValueError("weights must sum to a positive number")
    shares = {key: total * weight / whole for key, weight in weights.items()}
    result = {key: int(share) for key, share in shares.items()}
    left = total - sum(result.values())
    order = sorted(weights, key=lambda key: (-(shares[key] - result[key]), key))
    for key in order[:left]:
        result[key] += 1
    return result


def repo_quotas(counts: dict[str, int], size: int) -> dict[str, int]:
    """Every repository gets one problem; the rest go by repository size (largest remainder)."""
    if size < len(counts):
        raise ValueError(f"size {size} is smaller than the {len(counts)} repositories")
    if size > sum(counts.values()):
        raise ValueError(
            f"size {size} exceeds the {sum(counts.values())} available problems"
        )
    quotas = {
        repo: 1 + share
        for repo, share in largest_remainder(counts, size - len(counts)).items()
    }
    # A small repository can be given more than it has; its overflow goes to the
    # repositories with problems left, by the same rule (only then do results move).
    while over := {
        repo: q - counts[repo] for repo, q in quotas.items() if q > counts[repo]
    }:
        for repo, extra in over.items():
            quotas[repo] -= extra
        spare = {repo: counts[repo] for repo in counts if quotas[repo] < counts[repo]}
        for repo, extra in largest_remainder(spare, sum(over.values())).items():
            quotas[repo] += extra
    return quotas


def allocate(pool: dict[str, dict[str, list[str]]], size: int, seed: int) -> list[str]:
    """Instance ids for pool[repo][difficulty] -> ids: repo quotas, then difficulty quotas, then a seeded draw per cell."""
    quotas = repo_quotas(
        {repo: sum(map(len, bands.values())) for repo, bands in pool.items()}, size
    )
    chosen: list[str] = []
    for repo in sorted(pool):
        bands = {band: ids for band, ids in pool[repo].items() if ids}
        cells = largest_remainder(
            {band: len(ids) for band, ids in bands.items()}, quotas[repo]
        )
        for band in sorted(cells):
            draw = random.Random(f"{seed}:{repo}:{band}").sample(
                sorted(bands[band]), cells[band]
            )
            chosen.extend(sorted(draw))
    return chosen


def canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def seal(body: dict) -> dict:
    """Add sha256 and id to a problem set's other fields."""
    digest = hashlib.sha256(canonical(body)).hexdigest()
    return {**body, "id": f"{digest[:8]}-{len(body['instances'])}", "sha256": digest}


def _exact(record: object, keys: set[str], where: str) -> dict:
    if not isinstance(record, dict) or set(record) != keys:
        found = sorted(record) if isinstance(record, dict) else type(record).__name__
        raise ProblemSetError(f"{where}: expected keys {sorted(keys)}, found {found}")
    return record


def _forbidden(value: object, where: str) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in FORBIDDEN_KEYS:
                raise ProblemSetError(f"{where}: forbidden key {key!r}")
            _forbidden(item, where)
    elif isinstance(value, list):
        for item in value:
            _forbidden(item, where)


def _check_problems(instances: list) -> None:
    for instance in instances:
        _exact(instance, _INSTANCE_KEYS, "instance")
        _exact(instance["env"], _ENV_KEYS, f"{instance['id']} env")
        if instance["difficulty"] not in DIFFICULTIES:
            raise ProblemSetError(
                f"{instance['id']}: unknown difficulty {instance['difficulty']!r}"
            )


def _check_v2(record: dict) -> None:
    name, parent, source = record["name"], record["parent"], record["source"]
    if not isinstance(name, str) or not name.strip() or len(name) > NAME_MAX:
        raise ProblemSetError(f"name must be 1 to {NAME_MAX} characters")
    if parent is not None and not isinstance(parent, str):
        raise ProblemSetError("parent must be null or a problem-set id")
    kind = source.get("kind") if isinstance(source, dict) else None
    if kind not in KINDS:
        raise ProblemSetError(f"unknown source kind {kind!r}")
    _exact(source, _SOURCE_KEYS_V2[kind] | ({"skipped"} & set(source)), "source")
    instances = record["instances"]
    if kind == "commit0":
        for instance in instances:
            _exact(instance, _LIBRARY_KEYS, "instance")
            _exact(instance["env"], _ENV_KEYS, f"{instance['id']} env")
    else:
        _check_problems(instances)
    ids = [instance["id"] for instance in instances]
    if ids != sorted(set(ids)):
        raise ProblemSetError("instances must be sorted by id without duplicates")


def validate(data: object) -> dict:
    """The problem set itself, or ProblemSetError for any deviation."""
    _forbidden(data, "problem set")
    version = data.get("v") if isinstance(data, dict) else None
    if version not in VERSIONS:
        raise ProblemSetError(f"unknown problem-set version {version!r}")
    record = _exact(data, _TOP_KEYS if version == 1 else _TOP_KEYS_V2, "problem set")
    instances = record["instances"]
    if not isinstance(instances, list) or not instances:
        raise ProblemSetError("instances must be a non-empty list")
    if version == 1:
        source = record["source"]
        _exact(
            source,
            _SOURCE_KEYS
            | ({"skipped"} & set(source if isinstance(source, dict) else ())),
            "source",
        )
        _check_problems(instances)
    else:
        _check_v2(record)
    body = {key: value for key, value in record.items() if key not in ("id", "sha256")}
    expected = seal(body)
    if (record["sha256"], record["id"]) != (expected["sha256"], expected["id"]):
        raise ProblemSetError("problem set hash does not match its content")
    return record


def load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ProblemSetError(f"{path}: {error}") from None
    record = validate(data)
    if path.stem != record["id"]:
        raise ProblemSetError(
            f"{path.name}: file name does not match id {record['id']}"
        )
    parent = record.get("parent")
    if parent is not None and not (path.parent / f"{parent}.json").is_file():
        raise ProblemSetError(f"{path.name}: parent {parent} does not exist")
    return record


def save(record: dict, directory: Path) -> Path:
    """Write a new problem set; an existing one is never overwritten."""
    validate(record)
    path = directory / f"{record['id']}.json"
    with path.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, indent=1) + "\n")
    return path


def _panda_fetch(kind: str, ids: list[str], revision: str) -> dict:
    # Imported here: panda runs this module on an older Python that cannot parse panda_link.
    from watt_bench import panda_link

    return panda_link.fetch(kind, ids, revision)


def create(
    kind: str,
    ids: list[str],
    name: str,
    parent: str | None,
    fetch=_panda_fetch,
) -> dict:
    """R5: fetch stripped fields at the cached catalog's revision, validate (exists, same kind,
    no duplicates, non-empty, parent exists), sort by id, seal. Returns the sealed record, not saved."""
    if kind not in KINDS:
        raise ProblemSetError(f"unknown source kind {kind!r}")
    if not ids:
        raise ProblemSetError("no problems were chosen")
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:
        raise ProblemSetError(f"chosen more than once: {', '.join(repeated)}")
    if parent is not None:
        try:
            parent_kind = kind_of(load(DIRECTORY / f"{parent}.json"))
        except ProblemSetError:
            raise ProblemSetError(f"parent {parent} does not exist") from None
        if parent_kind != kind:
            raise ProblemSetError(f"parent {parent} is a {parent_kind} set, not {kind}")
    from watt_bench import catalog

    fetched = fetch(kind, ids, catalog.revision(kind))
    if fetched["unknown"]:
        raise ProblemSetError(
            f"not in {kind}: {', '.join(fetched['unknown'])}", fetched["unknown"]
        )
    record = seal(
        {
            "v": 2,
            "name": name,
            "parent": parent,
            "source": {"kind": kind, **fetched["source"]},
            "instances": sorted(fetched["instances"], key=lambda i: i["id"]),
        }
    )
    return validate(record)


def main(argv: list[str] | None = None) -> int:
    """R7: create, save, print the id."""
    parser = argparse.ArgumentParser(prog="python3 -m watt_bench.problem_sets")
    command = parser.add_subparsers(dest="command", required=True).add_parser(
        "create", help="write a hand-picked problem set and print its id"
    )
    command.add_argument("--source", required=True, choices=KINDS)
    command.add_argument("--name", required=True)
    command.add_argument("--parent")
    command.add_argument("ids", nargs="+", metavar="id")
    args = parser.parse_args(argv)
    try:
        record = create(args.source, args.ids, args.name, args.parent)
        save(record, DIRECTORY)
    except FileExistsError:
        print("already exists", file=sys.stderr)
    except (ProblemSetError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1
    print(record["id"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
