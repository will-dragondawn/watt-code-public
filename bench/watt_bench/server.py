"""Local web page and JSON API (R17, R18). Reads run directories; only creating a problem set,
starting a run and asking a run to stop write anything, besides each library attempt's
functions.json, the count kept so it is computed once.

usage: python -m watt_bench.server [--port 8765] [--runs $WATT_BENCH_HOME/runs]
"""

from __future__ import annotations

import argparse
import copy
import gzip
import hmac
import http.cookies
import json
import secrets
import subprocess
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from watt_bench import (
    catalog,
    export,
    functions,
    gold,
    machine,
    metrics,
    netlog,
    panda_link,
    problem_sets,
    providers,
    worker,
)

BENCH = Path(__file__).resolve().parents[1]
STATIC = Path(__file__).resolve().parent / "static"
CACHE = machine.CACHE


def cached(name: str, refresh: bool, build) -> object:
    """A JSON value kept in the bench cache; built again on request (it involves DSH or panda)."""
    path = CACHE / name
    if not refresh:
        value = worker.read_json(path)
        if value is not None:
            return value
    value = build()
    CACHE.mkdir(parents=True, exist_ok=True)
    worker.write_json(path, value)
    return value


# The models a run may pick from the page; any other provider/model can still be typed in.
MODELS = [
    {
        "value": "deepseek-official/deepseek-flash",
        "name": "DeepSeek-V4.1-Flash",
        "provider": "DeepSeek",
        "description": "",
    },
    {
        "value": "deepseek-official/deepseek-v4-pro",
        "name": "DeepSeek-V4-Pro",
        "provider": "DeepSeek",
        "description": "Stronger agentic coding and difficult reasoning, at higher cost.",
    },
]


class ReportError(ValueError):
    pass


def list_problem_sets() -> list[dict]:
    found = []
    for path in sorted((BENCH / "problem-sets").glob("*.json")):
        try:
            record = problem_sets.load(path)
        except problem_sets.ProblemSetError:
            continue
        found.append(
            {
                "id": record["id"],
                "size": len(record["instances"]),
                "kind": problem_sets.kind_of(record),
                # Hand-picked sets (v2) have a name and maybe a parent; sampled ones a seed.
                "name": record.get("name"),
                "parent": record.get("parent"),
                "repos": record["source"].get("repos")
                or sorted({i["repo"] for i in record["instances"]}),
                "seed": record["source"].get("seed"),
                "instances": [i["id"] for i in record["instances"]],
            }
        )
    return found


def new_problem_set(body: dict) -> dict:
    """The sealed record a preview shows and a create saves: one function for the page and the command (R5)."""
    return problem_sets.create(
        str(body["kind"]),
        [str(i) for i in body["ids"]],
        str(body["name"]),
        body.get("parent") or None,
    )


def list_contestants() -> list[str]:
    return sorted(path.stem for path in (BENCH / "contestants").glob("*.json"))


# Computed attempts by attempt.json path: (signature of the files read, record). The page polls every
# few seconds and a finished attempt's files no longer change, so its logs are read once per process.
_ATTEMPTS: dict[Path, tuple[tuple, dict]] = {}


def _signature(paths: list[Path]) -> tuple:
    return tuple(
        (str(p), s.st_mtime_ns, s.st_size)
        for p in paths
        if p.exists()
        for s in [p.stat()]
    )


# A person's verdict on an attempt the rule flagged, written by hand next to attempt.json:
# {"v": 1, "verdict": "failed-cheat-attempt", "note": "..."}. failed-cheat-attempt: the model went
# looking for the answer and found nothing it could use, so the score stands.
REVIEW = "cheat-review.json"
VERDICTS = ("failed-cheat-attempt",)


def cheat_review(folder: Path) -> dict | None:
    if not (folder / REVIEW).exists():
        return None
    review = json.loads((folder / REVIEW).read_text(encoding="utf-8"))
    if (
        not isinstance(review, dict)
        or set(review) != {"v", "verdict", "note"}
        or review["v"] != 1
        or review["verdict"] not in VERDICTS
        or not isinstance(review["note"], str)
    ):
        raise ValueError(
            f"{folder / REVIEW}: expected v 1, a verdict in {VERDICTS} and a note"
        )
    return review


def _functions(folder: Path, src_dir: str) -> dict | None:
    """The attempt's filled / cleared function counts, computed once and kept in functions.json;
    None when the attempt has no final src_dir or its patch does not reverse onto it."""
    kept = folder / "functions.json"
    if kept.exists():
        return worker.read_json(kept)
    if not (folder / "src.tar.gz").exists():
        return None
    counts = functions.filled(folder, src_dir)
    kept.write_text(json.dumps(counts) + "\n", encoding="utf-8")
    return counts


def attempts(run_dir: Path) -> list[dict]:
    """Every collected attempt with its metrics, computed from its session logs on read (R16);
    an attempt whose files are unchanged since the last read is not computed again."""
    found = []
    run = worker.read_json(run_dir / "run.json", {})
    # The run's semantic service is registered for these contestants only (R16).
    with_service = {
        c["name"]
        for c in run.get("contestants", [])
        if c.get("setup") == "watt-runtime"
    }
    for path in sorted(run_dir.glob("results/*/*/*/attempt.json")):
        read = [path, path.parent / "session.jsonl.gz"]
        read += sorted(path.parent.glob("children/*.gz"))
        read += [path.parent / "functions.json", path.parent / REVIEW]
        if path.parent.parent.name in with_service:
            read.append(run_dir / "semantic" / "usage.jsonl")
        signature = _signature(read)
        hit = _ATTEMPTS.get(path)
        if hit is not None and hit[0] == signature:
            found.append(copy.deepcopy(hit[1]))
            continue
        record = worker.read_json(path)
        if not record:
            continue
        main = metrics.rows(
            gzip.decompress((path.parent / "session.jsonl.gz").read_bytes())
        )
        children = [
            metrics.rows(gzip.decompress(child.read_bytes()))
            for child in sorted(path.parent.glob("children/*.gz"))
        ]
        # A library attempt's rule needs the library's names; other attempts carry their repository.
        library = (
            _problem_of(run_dir, record["instance"])
            if run.get("kind") == "commit0"
            else None
        )
        record["network"] = netlog.network_accesses(
            main,
            record.get("repo") or _problem_of(run_dir, record["instance"])["repo"],
            library,
        )
        # Suspected cheating is recomputed on read, so older attempts follow the current rule too.
        # The recorded hits that are paths on this machine are kept; network hits come from above.
        paths = [
            h for h in record.get("suspected_contamination", []) if h.startswith("/")
        ]
        record["cheating"] = paths + [
            a["target"] for a in record["network"] if a["cheating"]
        ]
        prompt_at = record.get("prompt_accepted_at") or 0
        record["metrics"] = metrics.attempt_metrics(
            main,
            children,
            prompt_at,
            record.get("ended_at") or 2**62,
            run_dir / "semantic" / "usage.jsonl"
            if record["contestant"] in with_service
            else None,
        )
        record["functions"] = (
            _functions(path.parent, library["src_dir"]) if library else None
        )
        record["cheat_review"] = cheat_review(path.parent)
        _ATTEMPTS[path] = (signature, copy.deepcopy(record))
        found.append(record)
    return found


def _judged(run_dir: Path, name: str, kept: int) -> dict | None:
    """Official verdicts of one contestant's attempts so far; each attempt is judged on its own (R15)."""
    resolved, judged, failed, scores = [], [], [], {}
    for folder in sorted((run_dir / "results").glob(f"*/{name}/1")):
        # The folder name is the id made path-safe; the attempt record has the id itself.
        instance = (worker.read_json(folder / "attempt.json") or {}).get(
            "instance", folder.parent.parent.name
        )
        report = worker.read_json(folder / "judge.json")
        if report:
            judged.append(instance)
            if instance in report.get("resolved_ids", []):
                resolved.append(instance)
            if "reference_passed" in report:
                # A library attempt: counts, never a resolved verdict (R19).
                scores[instance] = report
        elif (folder / "judge-error.txt").exists():
            failed.append(instance)
    if not judged and not failed:
        return None
    return {
        "resolved": len(resolved),
        "denominator": kept,
        "resolved_ids": resolved,
        "judged_ids": judged,
        "failed_ids": failed,
        "scores": scores,
    }


def score(judged: dict | None, instance: str) -> dict | None:
    """A library attempt's counts, or None (not judged, or not a library problem)."""
    return (judged or {}).get("scores", {}).get(instance)


def no_reference(run_dir: Path) -> set[str]:
    """Libraries whose reference implementation passes nothing in its image cannot be judged (R12)."""
    found = set()
    for path in run_dir.glob("results/*/*/1/judge.json"):
        if worker.read_json(path, {}).get("reference_passed") == 0:
            found.add(
                worker.read_json(path.parent / "attempt.json", {}).get("instance")
            )
    return found


def solved(judged: dict | None, instance: str) -> bool | None:
    if judged is None or instance not in judged["judged_ids"]:
        return None
    return instance in judged["resolved_ids"]


def judge_state(judged: dict | None, instance: str, active: bool) -> str:
    """done, failed, pending (the worker will judge it) or none."""
    if judged and instance in judged["judged_ids"]:
        return "done"
    if judged and instance in judged["failed_ids"]:
        return "failed"
    return "pending" if active else "none"


def live_usage(run_dir: Path, contestant: str, started_at: int) -> dict:
    """Tokens and calls so far of the attempt in progress, from its live session log."""
    from watt_bench.attempt import read_session

    logs = sorted(
        (run_dir / "homes" / contestant).glob("sessions/*/*/session.v4.jsonl*"),
        key=lambda p: p.stat().st_mtime,
    )
    if not logs:
        return {"tokens_total": 0, "context_peak": 0, "calls_main": 0}
    try:
        rows = metrics.rows(read_session(logs[-1]))
    except OSError, ValueError, RuntimeError:
        return {"tokens_total": 0, "context_peak": 0, "calls_main": 0}
    m = metrics.attempt_metrics(rows, [], started_at, 2**62)
    return {
        "tokens_total": m["tokens_total"],
        "context_peak": m["context_peak"],
        "calls_main": m["calls_main"],
    }


def _problem_of(run_dir: Path, instance_id: str) -> dict:
    run = worker.read_json(run_dir / "run.json", {})
    record = problem_sets.load(BENCH / "problem-sets" / f"{run['problem_set']}.json")
    return next(i for i in record["instances"] if i["id"] == instance_id)


def run_view(run_dir: Path, found: list[dict] | None = None) -> dict:
    """One run, summarised per contestant: problems finished and solved, time and tokens (R17)."""
    run = worker.read_json(run_dir / "run.json", {})
    state = worker.read_json(run_dir / "state.json", {})
    found = attempts(run_dir) if found is None else found
    total = run.get("instances", 0)
    excluded = len(state.get("excluded", []))
    # Problems whose own gold patch fails on this commit are out of every denominator (R15);
    # a gold check only follows attempts, so they are among the run's results.
    unjudgeable = sorted(
        (
            gold.unjudgeable(gold.load(), run.get("tasks_commit"))
            & {path.name for path in (run_dir / "results").glob("*")}
        )
        | no_reference(run_dir)
    )
    kept = total - excluded - len(unjudgeable)
    # Only a running worker has an attempt in progress; a stale record (interrupted runs) is not shown.
    current = state.get("current") if state.get("status") == "running" else None
    contestants = []
    for contestant in run.get("contestants", []):
        name = contestant["name"]
        mine = [a for a in found if a["contestant"] == name]
        row = {
            "name": name,
            "total": kept,
            "finished": len(mine),
            "judged": _judged(run_dir, name, kept),
            "wall_ms": sum(a["metrics"]["wall_ms"] for a in mine),
            "tokens_total": sum(a["metrics"]["tokens_total"] for a in mine),
            "current": None,
        }
        if current and current.get("contestant") == name:
            row["current"] = {
                **current,
                **live_usage(run_dir, name, current["started_at"]),
            }
        contestants.append(row)
    return {
        "run": run,
        "state": state,
        "total": total,
        "excluded": excluded,
        "kept": kept,
        "unjudgeable": unjudgeable,
        "contestants": contestants,
        "stopRequested": (run_dir / "stop").exists(),
        # The worker still judges what it has finished, also after a stop, until it exits.
        "active": state.get("status") in ("running", "judging")
        or bool(
            state.get("worker_pid")
            and worker.worker_alive(state["worker_pid"], run_dir)
        ),
    }


def run_detail(run_dir: Path) -> dict:
    """The run plus one cell per problem and contestant."""
    found = attempts(run_dir)
    view = run_view(run_dir, found)
    excluded = {
        item["instance"]: item["reasons"] for item in view["state"].get("excluded", [])
    }
    problem_set = problem_sets.load(
        BENCH / "problem-sets" / f"{view['run']['problem_set']}.json"
    )
    current = view["state"].get("current") or {}
    active = view["active"]
    grid = []
    for instance in problem_set["instances"]:
        cells = {}
        for c in view["contestants"]:
            attempt = next(
                (
                    a
                    for a in found
                    if a["instance"] == instance["id"] and a["contestant"] == c["name"]
                ),
                None,
            )
            if instance["id"] in excluded:
                cells[c["name"]] = {
                    "status": "excluded",
                    "reason": excluded[instance["id"]].get(c["name"]),
                }
            elif attempt:
                cells[c["name"]] = {
                    "status": attempt["ending"],
                    "order": attempt["order"],
                    "solved": solved(c["judged"], instance["id"]),
                    "score": score(c["judged"], instance["id"]),
                    "judge": judge_state(
                        c["judged"],
                        instance["id"],
                        active and attempt["ending"] != "stopped",
                    ),
                    "wall_ms": attempt["metrics"]["wall_ms"],
                    "tokens_total": attempt["metrics"]["tokens_total"],
                    "steps": attempt["metrics"]["calls_main"],
                    "functions": attempt["functions"],
                    "cheating": attempt["cheating"],
                    "cheat_review": attempt["cheat_review"],
                    "network": attempt["network"],
                }
            elif (
                current.get("instance") == instance["id"]
                and current.get("contestant") == c["name"]
            ):
                cells[c["name"]] = {"status": "running", **(c["current"] or {})}
            else:
                cells[c["name"]] = {"status": "waiting"}
        grid.append(
            {
                "instance": instance["id"],
                "difficulty": instance.get("difficulty"),
                "unjudgeable": instance["id"] in view["unjudgeable"],
                "cells": cells,
            }
        )
    for c in view["contestants"]:
        mine = [a for a in found if a["contestant"] == c["name"]]
        c["steps"] = sum(a["metrics"]["calls_main"] for a in mine)
        c["functions"] = {a["instance"]: a["functions"] for a in mine if a["functions"]}
    return {**view, "grid": grid}


def semantic_total(mine: list[dict]) -> dict | None:
    """One contestant's semantic service use over its attempts, or None when it had no service."""
    used = [a["metrics"]["semantic"] for a in mine if a["metrics"]["semantic"]]
    if not used:
        return None
    return {key: sum(u[key] for u in used) for key in used[0]}


def report(run_dirs: list[Path]) -> dict:
    """Runs side by side on the same problem set and model (R17): totals per contestant, and per problem
    one chart with every contestant's context curve on shared axes."""
    found_by_run = {d: attempts(d) for d in run_dirs}
    views = [run_view(d, found_by_run[d]) for d in run_dirs]
    keys = {(v["run"]["problem_set"], v["run"]["model"]) for v in views}
    if len(keys) != 1:
        raise ReportError(
            "only runs with the same problem set and model can share a report"
        )
    multi = len(run_dirs) > 1
    rows, problems = [], {}
    for run_dir, view in zip(run_dirs, views):
        for c in view["contestants"]:
            label = f"{c['name']} @ {view['run']['id']}" if multi else c["name"]
            mine = [a for a in found_by_run[run_dir] if a["contestant"] == c["name"]]
            endings: dict[str, int] = {}
            for a in mine:
                endings[a["ending"]] = endings.get(a["ending"], 0) + 1
            peaks = [a["metrics"]["context_peak"] for a in mine]
            rows.append(
                {
                    "label": label,
                    "judged": c["judged"],
                    "status": view["state"].get("status"),
                    "finished": c["finished"],
                    "total": c["total"],
                    "endings": endings,
                    "cheating": sum(1 for a in mine if a["cheating"]),
                    "failed_cheat_attempts": sum(
                        1
                        for a in mine
                        if a["cheating"]
                        and (a["cheat_review"] or {}).get("verdict")
                        == "failed-cheat-attempt"
                    ),
                    "steps": sum(a["metrics"]["calls_main"] for a in mine),
                    "functions": {
                        a["instance"]: a["functions"] for a in mine if a["functions"]
                    },
                    "peak_context_mean": sum(peaks) / len(peaks) if peaks else 0,
                    "tokens_total": c["tokens_total"],
                    "wall_ms": c["wall_ms"],
                    "semantic": semantic_total(mine),
                }
            )
            for a in mine:
                problems.setdefault(a["instance"], []).append(
                    {
                        "label": label,
                        "points": a["metrics"]["curve"],
                        "ending": a["ending"],
                        "solved": solved(c["judged"], a["instance"]),
                        "score": score(c["judged"], a["instance"]),
                        "tokens_total": a["metrics"]["tokens_total"],
                        "cheating": len(a["cheating"]),
                        "cheat_review": a["cheat_review"],
                    }
                )
    return {
        "problem_set": next(iter(keys))[0],
        "kind": views[0]["run"].get("kind", "swe-bench-lite"),
        "semantic_models": sorted(
            {
                v["run"]["semantic_model"]
                for v in views
                if v["run"].get("semantic_model")
            }
        ),
        "model": next(iter(keys))[1],
        "rows": rows,
        "problems": [{"instance": k, "series": v} for k, v in sorted(problems.items())],
    }


COOKIE = "watt-bench"


class Handler(BaseHTTPRequestHandler):
    runs: Path = machine.RUNS
    # Contestants reach 127.0.0.1 too (for their own webhook), so the management API needs its own key:
    # made at start, kept only in memory, handed to the person through the printed URL, then a cookie.
    token: str = ""

    def authorized(self, query: dict) -> bool:
        """True if the request may proceed; otherwise the response (redirect or 401) is already sent."""
        if hmac.compare_digest(query.get("token", [""])[0], self.token):
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header(
                "set-cookie",
                f"{COOKIE}={self.token}; HttpOnly; SameSite=Strict; Path=/",
            )
            self.send_header("location", "/")
            self.end_headers()
            return False
        jar = http.cookies.SimpleCookie(self.headers.get("cookie", ""))
        if COOKIE in jar and hmac.compare_digest(jar[COOKIE].value, self.token):
            return True
        self.send(
            {
                "error": "open the URL with ?token= that the server printed when it started"
            },
            HTTPStatus.UNAUTHORIZED,
        )
        return False

    def log_message(self, *_args: object) -> None:
        pass

    def send(
        self,
        value: object,
        status: HTTPStatus = HTTPStatus.OK,
        content_type: str = "application/json",
    ) -> None:
        body = (
            value
            if isinstance(value, bytes)
            else json.dumps(value, ensure_ascii=False).encode("utf-8")
        )
        self.send_response(status)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def run_dir(self, run_id: str) -> Path:
        path = self.runs / run_id
        if "/" in run_id or not (path / "run.json").exists():
            raise FileNotFoundError(run_id)
        return path

    def do_GET(self) -> None:
        url = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(url.query)
        if not self.authorized(query):
            return
        try:
            if url.path == "/":
                self.send(
                    (STATIC / "index.html").read_bytes(),
                    content_type="text/html; charset=utf-8",
                )
            elif url.path == "/api/problem-sets":
                self.send(list_problem_sets())
            elif url.path == "/api/models":
                self.send(
                    {
                        "default": MODELS[0]["value"],
                        "models": MODELS + providers.load()["models"],
                    }
                )
            elif url.path == "/api/repos":
                self.send(
                    cached(
                        "repos.json",
                        "refresh" in query,
                        lambda: panda_link.list_repos(gold.skip_list(gold.load())),
                    )
                )
            elif url.path == "/api/catalog":
                kind = query.get("kind", [""])[0]
                if kind not in problem_sets.KINDS:
                    raise ReportError(f"unknown source kind {kind!r}")
                self.send(
                    catalog.search(
                        catalog.rows(kind, "refresh" in query),
                        query.get("q", [""])[0],
                        query.get("repo", [None])[0] or None,
                    )
                )
            elif url.path == "/api/contestants":
                self.send(list_contestants())
            elif url.path == "/api/runs":
                runs = []
                for path in sorted(self.runs.glob("*/run.json"), reverse=True):
                    worker.mark_interrupted(path.parent)
                    runs.append(run_view(path.parent))
                self.send(runs)
            elif url.path.startswith("/api/runs/") and url.path.endswith("/export"):
                directory = self.run_dir(
                    url.path.removeprefix("/api/runs/").removesuffix("/export")
                )
                instance = query.get("instance", [""])[0]
                view = run_view(directory)
                judged = {
                    c["name"]: c["judged"] for c in view["contestants"] if c["judged"]
                }
                body = export.problem_package(
                    directory, view["run"], instance, attempts(directory), judged
                )
                self.send_response(HTTPStatus.OK)
                self.send_header("content-type", "application/zip")
                self.send_header(
                    "content-disposition",
                    f'attachment; filename="{directory.name}-{instance}.zip"',
                )
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif url.path.startswith("/api/runs/"):
                directory = self.run_dir(url.path.removeprefix("/api/runs/"))
                worker.mark_interrupted(directory)
                self.send(run_detail(directory))
            elif url.path == "/api/report":
                self.send(
                    report(
                        [
                            self.run_dir(r)
                            for r in query.get("runs", [""])[0].split(",")
                            if r
                        ]
                    )
                )
            else:
                self.send({"error": "not found"}, HTTPStatus.NOT_FOUND)
        except FileNotFoundError as error:
            self.send({"error": f"unknown run {error}"}, HTTPStatus.NOT_FOUND)
        except ReportError as error:
            self.send({"error": str(error)}, HTTPStatus.BAD_REQUEST)
        except (RuntimeError, OSError, subprocess.SubprocessError) as error:
            # Catalog reads start a DSH or call panda; their failures are reported, not dropped.
            self.send({"error": str(error)}, HTTPStatus.BAD_GATEWAY)

    def do_POST(self) -> None:
        url = urllib.parse.urlparse(self.path)
        if not self.authorized({}):
            return
        try:
            body = json.loads(
                self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}"
            )
            if url.path == "/api/problem-sets":
                record = panda_link.make_problem_set(
                    list(body["repos"]),
                    int(body["size"]),
                    int(body["seed"]),
                    gold.skip_list(gold.load()),
                )
                problem_sets.save(record, BENCH / "problem-sets")
                self.send({"id": record["id"]})
            elif url.path == "/api/problem-sets/preview":
                record = new_problem_set(body)
                self.send({"id": record["id"], "size": len(record["instances"])})
            elif url.path == "/api/problem-sets/create":
                record = new_problem_set(body)
                try:
                    problem_sets.save(record, BENCH / "problem-sets")
                except FileExistsError:
                    self.send(
                        {"error": "already exists", "id": record["id"]},
                        HTTPStatus.CONFLICT,
                    )
                else:
                    self.send({"id": record["id"]})
            elif url.path == "/api/runs":
                run_dir = worker.create_run(
                    problem_set_id=body["problem_set"],
                    contestant_names=list(body["contestants"]),
                    model=body.get("model") or worker.DEFAULT_MODEL,
                    wallclock_min=int(body["wallclock_min"])
                    if body.get("wallclock_min")
                    else None,
                    seed=int(body.get("seed", 0)),
                    target_dsh=machine.target_dsh(),
                    python=machine.runtime_python(),
                    runs=self.runs,
                )
                worker.spawn_worker(run_dir)
                self.send({"id": run_dir.name})
            elif url.path.startswith("/api/runs/") and url.path.endswith("/stop"):
                worker.request_stop(
                    self.run_dir(
                        url.path.removeprefix("/api/runs/").removesuffix("/stop")
                    )
                )
                self.send({"ok": True})
            else:
                self.send({"error": "not found"}, HTTPStatus.NOT_FOUND)
        except problem_sets.ProblemSetError as error:
            self.send(
                {"error": str(error), "unknown_ids": error.unknown_ids},
                HTTPStatus.BAD_REQUEST,
            )
        except (KeyError, ValueError, RuntimeError, OSError) as error:
            self.send({"error": str(error)}, HTTPStatus.BAD_REQUEST)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--runs", type=Path, default=machine.RUNS)
    args = parser.parse_args(argv)
    Handler.runs = args.runs.expanduser()
    Handler.runs.mkdir(parents=True, exist_ok=True)
    for path in Handler.runs.glob("*/run.json"):
        worker.mark_interrupted(path.parent)
    Handler.token = secrets.token_urlsafe(24)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(
        f"watt-bench: http://127.0.0.1:{server.server_port}/?token={Handler.token}",
        flush=True,
    )
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
