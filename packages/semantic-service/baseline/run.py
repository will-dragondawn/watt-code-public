"""Run the samples on one configuration and record the result.

    <python> -m baseline.run --dir <service directory> --label <name> --runs 3
                             [--case NAME] [--note TEXT]

Run it in ``packages/semantic-service`` on the service's environment. It calls
the reading pipeline directly (no HTTP), one question per ``run_read``, the way
the service does, with the model of the service directory's config file. It
writes ``baseline/results/<label>.json`` and appends the label's row to
``baseline/RESULTS.md``; ``python -m baseline.run --check`` recomputes every row
of the table from the result files and fails when one differs.

What a row's numbers mean: "passed" is questions passed out of all, per run;
"seconds" is the median over the runs of a run's total time (its questions run
one after another); tokens and dollars are the mean of a run.

A question may carry ``"sections": {"<document name>": [[line_start, line_end]]}``
to read only those lines. When the same case also has the question without
sections under the id before ``@`` (``q7`` and ``q7@sections``), the row's last
column sets the two side by side: median seconds and mean dollars, whole file
first.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import importlib
import json
import statistics
import sys
import tomllib
from pathlib import Path

from semantic_service import server, settings
from semantic_service.reading.model import build_client, build_route
from semantic_service.reading.model_client import StructuredModel
from semantic_service.reading.pipeline import run_read
from semantic_service.reading.request import DocumentRef, Question, ReadRequest

from . import judge

HERE = Path(__file__).resolve().parent
TABLE_HEAD = (
    "# Baseline results\n\n"
    "One row per configuration, three runs each; `python -m baseline.run --check` recomputes "
    "the rows from `results/*.json`.\n\n"
    "- passed per run: questions passed out of all. A question passes only when the status is "
    "`answered` (or `unanswered` where that is expected), the answer has every expected word and "
    "the citations cover every expected fragment.\n"
    "- seconds: the median over the runs of a run's total time; the questions run one after another.\n"
    "- tokens and dollars: the mean of a run. The second and third run hit the provider's prompt "
    "cache, so this is lower than a cold run; the result files have every run.\n"
    "- whole file → sections: a question whose id ends in `@sections` reads only the lines its "
    "`sections` give; with the question of the same id before the `@` in the same case it is a "
    "pair, shown as median seconds and mean dollars, whole file first.\n\n"
    "| label | model | passed per run | seconds | input / cached / output tokens | dollars | kept | whole file → sections |\n"
    "|---|---|---|---|---|---|---|---|\n"
)


def price(prices: dict, model: str, question: dict) -> float:
    """Dollars for one question at the model's listed prices (per million tokens)."""
    listed = prices["models"][model]
    fresh = question["input_tokens"] - question["cache_read_tokens"]
    return (
        fresh * listed["input"]
        + question["cache_read_tokens"] * listed["cache_read"]
        + question["output_tokens"] * listed["output"]
    ) / 1_000_000


def row(record: dict) -> str:
    """The table row of one result file; ``--check`` compares it with the table."""
    runs = record["runs"]
    passed = ", ".join(
        f"{sum(q['passed'] for q in run)}/{len(run)}" for run in runs
    )  # fmt: skip
    seconds = statistics.median(sum(q["wall_ms"] for q in run) for run in runs) / 1000

    def mean(key: str) -> float:
        return statistics.mean(sum(q[key] for q in run) for run in runs)

    tokens = " / ".join(
        f"{mean(key):.0f}" for key in ("input_tokens", "cache_read_tokens", "output_tokens")
    )  # fmt: skip

    def of(key: tuple[str, str]) -> str:
        found = [q for run in runs for q in run if (q["case"], q["question_id"]) == key]
        return (
            f"{statistics.median(q['wall_ms'] for q in found) / 1000:.1f}s "
            f"${statistics.mean(q['dollars'] for q in found):.4f}"
        )

    asked = dict.fromkeys((q["case"], q["question_id"]) for q in runs[0])
    pairs = "; ".join(
        f"{case}/{whole}: {of((case, whole))} → {of((case, name))}"
        for case, name in asked
        for whole, mark, _ in [name.partition("@")]
        if mark and (case, whole) in asked
    )
    return (
        f"| {record['label']} | {record['model']} | {passed} | {seconds:.1f} | {tokens} "
        f"| {mean('dollars'):.4f} | {record['note']} | {pairs} |\n"
    )


def cases(samples: Path, only: str | None) -> list[tuple[str, list[Path], list[dict]]]:
    found = []
    for directory in sorted(samples.iterdir()):
        if directory.is_dir() and only in (None, directory.name):
            documents = sorted((directory / "documents").iterdir())
            questions = json.loads((directory / "questions.json").read_text("utf-8"))
            found.append((directory.name, documents, questions))
    return found


async def one_run(loaded, client, selected) -> list[dict]:
    route = build_route(loaded.reading)
    answers = []
    for case, documents, questions in selected:
        paths = {str(path): path for path in documents}
        for question in questions:
            model = StructuredModel(
                client,
                route,
                timeout_ms=loaded.reading.timeout_ms,
                max_output_tokens=loaded.reading.max_output_tokens,
            )
            request = ReadRequest(
                documents=tuple(
                    DocumentRef(name=name, path=path, size_bytes=path.stat().st_size)
                    for name, path in paths.items()
                ),
                questions=(
                    Question(question["question_id"], question["text"], "explain"),
                ),
            )
            contents = {name: path.read_bytes() for name, path in paths.items()}
            sections = {
                name: server.selected_spans(
                    0,
                    server.File(
                        path=name,
                        sections=[
                            server.Section(line_start=first, line_end=last)
                            for first, last in question.get("sections", {}).get(path.name, [])
                        ],
                    ),
                    contents[name],
                )
                for name, path in paths.items()
            }  # fmt: skip
            result = await run_read(
                request,
                loaded.reading,
                call_structured=model,
                sections=sections,
                contents=contents,
            )
            raw = result.to_json()
            # Judged as the service returns it: a read that failed is ``partial``,
            # never a correct ``unanswered``.
            raw["questions"][0]["status"] = server._answer(result).status
            verdict = judge._evaluate(
                raw, [question], judge._new_cited_bytes(raw, paths)
            )
            metrics = raw["metrics"]
            answers.append(
                {
                    "case": case,
                    "question_id": question["question_id"],
                    "passed": verdict[question["question_id"]]["passed"],
                    "reasons": verdict[question["question_id"]]["reasons"],
                    "status": raw["questions"][0]["status"],
                    "gaps": raw["questions"][0]["gaps"],
                    "reported_model": metrics["reported_model"],
                    **{
                        key: metrics[key]
                        for key in (
                            "chunks", "skim_calls", "close_read_calls", "merge_calls", "attempts",
                            "input_tokens", "cache_read_tokens", "output_tokens", "stage_ms", "wall_ms",
                        )
                    },
                }
            )  # fmt: skip
            print(
                f"  {case}/{question['question_id']}: "
                f"{'pass' if answers[-1]['passed'] else 'FAIL ' + '; '.join(answers[-1]['reasons'])}"
                f"  {metrics['wall_ms'] / 1000:.1f}s",
                file=sys.stderr,
            )
    return answers


def check(results: Path, table: Path) -> int:
    text = table.read_text("utf-8") if table.exists() else ""
    rows = [line + "\n" for line in text.splitlines() if line.startswith("| ")][1:]
    expected = [
        row(json.loads(path.read_text("utf-8"))) for path in sorted(results.glob("*.json"))
    ]  # fmt: skip
    problems = [f"not in the table: {line}" for line in expected if line not in rows]
    problems += [
        f"no result file gives: {line}" for line in rows if line not in expected
    ]
    for problem in problems:
        print(problem.rstrip(), file=sys.stderr)
    return 1 if problems else 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m baseline.run")
    parser.add_argument("--dir", type=Path, default=settings.DEFAULT_DIRECTORY)
    parser.add_argument("--label")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--case")
    parser.add_argument("--note", default="")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--set", action="append", default=[], metavar="MODULE.NAME=VALUE", help=argparse.SUPPRESS)  # fmt: skip
    parser.add_argument("--samples", type=Path, default=HERE / "samples", help=argparse.SUPPRESS)  # fmt: skip
    parser.add_argument("--out", type=Path, default=HERE, help=argparse.SUPPRESS)
    args = parser.parse_args()
    results, table = args.out / "results", args.out / "RESULTS.md"
    if args.check:
        return check(results, table)
    if not args.label:
        parser.error("--label is required")
    try:
        loaded = settings.load(args.dir.expanduser())
    except settings.SettingsError as error:
        print(f"baseline: {error}", file=sys.stderr)
        return 2
    prices = tomllib.loads((args.out / "prices.toml").read_text("utf-8"))
    model = loaded.reading.model
    if model not in prices["models"]:
        print(f"baseline: prices.toml has no prices for {model}", file=sys.stderr)
        return 2
    # A trial's switch: a constant of a reading module, for this run only.
    for item in args.set:
        target, _, value = item.partition("=")
        module, _, name = target.partition(".")
        setattr(
            importlib.import_module(f"semantic_service.reading.{module}"),
            name,
            json.loads(value),
        )
    selected = cases(args.samples, args.case)
    client = build_client(build_route(loaded.reading), timeout_ms=loaded.reading.timeout_ms)  # fmt: skip

    async def all_runs() -> list[list[dict]]:
        runs = []
        for number in range(1, args.runs + 1):
            print(f"run {number} of {args.runs}", file=sys.stderr)
            runs.append(await one_run(loaded, client, selected))
        return runs

    runs = asyncio.run(all_runs())
    for run in runs:
        for question in run:
            question["dollars"] = price(prices, model, question)
    record = {
        "label": args.label,
        "at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        "model": model,
        "context_window": loaded.reading.context_window,
        "strict_tools": loaded.reading.strict_tools,
        "extra_body": dict(loaded.reading.extra_body),
        "max_concurrency": loaded.reading.max_concurrency,
        "prices": prices["models"][model],
        "case": args.case,
        "note": args.note,
        "set": args.set,
        "runs": runs,
    }
    results.mkdir(parents=True, exist_ok=True)
    (results / f"{args.label}.json").write_text(
        json.dumps(record, indent=1, ensure_ascii=False) + "\n", "utf-8"
    )
    if not table.exists():
        table.write_text(TABLE_HEAD, "utf-8")
    with table.open("a", encoding="utf-8") as handle:
        handle.write(row(record))
    print(row(record), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
