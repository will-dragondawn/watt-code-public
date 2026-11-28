"""Judge one contestant's predictions with the official swebench (R15); prints the report JSON.

usage: python -m watt_bench.panda.judge --predictions p.jsonl --dataset ID --revision REV
       --tasks DIR --tasks-commit C --run-id ID --out DIR [--gold-of INSTANCE ...]
The dataset is written to a local .jsonl at the recorded revision, because
`swebench eval` takes a HuggingFace id or a local file but no revision.
--gold-of builds the predictions from gold patches (AC-4 check; gold never leaves panda).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    for name in (
        "--dataset",
        "--revision",
        "--tasks",
        "--tasks-commit",
        "--run-id",
        "--out",
    ):
        parser.add_argument(name, required=True)
    parser.add_argument("--predictions")
    parser.add_argument("--gold-of", nargs="*", default=[])
    args = parser.parse_args(argv)
    from datasets import load_dataset

    out = Path(args.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    tasks = Path(args.tasks).expanduser()
    subprocess.run(
        ["git", "-C", str(tasks), "checkout", "-q", args.tasks_commit], check=True
    )
    rows = list(load_dataset(args.dataset, split="test", revision=args.revision))
    dataset = out / "dataset.jsonl"
    dataset.write_text("".join(json.dumps(row) + "\n" for row in rows))
    predictions = (
        Path(args.predictions).expanduser() if args.predictions else out / "gold.jsonl"
    )
    if args.gold_of:
        by_id = {row["instance_id"]: row for row in rows}
        predictions.write_text(
            "".join(
                json.dumps(
                    {
                        "instance_id": i,
                        "model_name_or_path": "gold",
                        "model_patch": by_id[i]["patch"],
                    }
                )
                + "\n"
                for i in args.gold_of
            )
        )
    ids = [
        json.loads(line)["instance_id"]
        for line in predictions.read_text().splitlines()
        if line.strip()
    ]
    command = [
        str(Path(sys.executable).parent / "swebench"),
        "eval",
        str(dataset),
        "-p",
        str(predictions),
        "--run-id",
        args.run_id,
        "--task-repo",
        str(tasks),
        "--report-dir",
        str(out),
        "-j",
        "4",
        *[part for i in ids for part in ("-i", i)],
    ]
    done = subprocess.run(command, cwd=out, capture_output=True, text=True)
    (out / "eval.log").write_text(done.stdout + done.stderr)
    reports = sorted(out.glob(f"*.{args.run_id}.json"))
    if done.returncode != 0 or not reports:
        print(
            f"swebench eval failed ({done.returncode}); see {out / 'eval.log'}",
            file=sys.stderr,
        )
        return 1
    sys.stdout.write(reports[-1].read_text())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
