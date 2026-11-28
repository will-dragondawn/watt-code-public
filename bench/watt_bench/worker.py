"""A run: created once (run.json), executed by one background worker process (R6, R8, R15, R18).

All state lives in the run directory; the web page only reads it. A stop
request is a file named `stop` in the run directory.

usage: python -m watt_bench.worker <run-dir>
"""

from __future__ import annotations

import gzip
import json
import os
import queue
import secrets
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from watt_bench import (
    attempt,
    contestants,
    gold,
    machine,
    panda_link,
    problem_sets,
    providers,
    semantic,
    snapshot,
    workdir,
)
from watt_bench.dsh import Dsh, DshError, group_belongs_to, stop_group, stop_home

BENCH = Path(__file__).resolve().parents[1]
REPO = BENCH.parent
DEFAULT_MODEL = "deepseek-official/deepseek-flash"
# Wall-clock limit per attempt when the run does not set one (R15).
DEFAULT_WALLCLOCK_MIN = {"swe-bench-lite": 60, "commit0": 180}
MAX_CONSECUTIVE_CRASHES = 3


def write_json(path: Path, value: object) -> None:
    """Atomic replace, so a reader never sees half a file."""
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    os.replace(temporary, path)


def result_dir(run_dir: Path, instance_id: str, contestant: str) -> Path:
    """Where one attempt's results go; a library id (owner/name) is one directory name here."""
    return run_dir / "results" / instance_id.replace("/", "__") / contestant / "1"


def read_json(path: Path, default: object = None) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return default


def create_run(
    *,
    problem_set_id: str,
    contestant_names: list[str],
    model: str = DEFAULT_MODEL,
    wallclock_min: int | None = None,
    seed: int = 0,
    target_dsh: Path,
    python: str,
    runs: Path = machine.RUNS,
) -> Path:
    """Write run.json and the code snapshot; refuses temp areas (agents can write there)."""
    runs = snapshot.refuse_temp(runs)
    problem_set = problem_sets.load(BENCH / "problem-sets" / f"{problem_set_id}.json")
    loaded = [
        contestants.load(BENCH / "contestants", name) for name in contestant_names
    ]
    kind = problem_sets.kind_of(problem_set)
    if any(c.setup == "watt-runtime" for c in loaded):
        # The run does not start without the service its watt-code contestant is to have (R16).
        semantic.config_dir()
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    run_dir = runs / run_id
    run_dir.mkdir(parents=True)
    version = snapshot.take(REPO, run_dir / "snapshot", target_dsh)
    config = providers.load()
    provider_versions = providers.snapshot(
        config, providers.needed(config, model), run_dir / "snapshot" / "providers"
    )
    target_commit = subprocess.run(
        ["git", "-C", str(target_dsh), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    write_json(
        run_dir / "run.json",
        {
            "v": 1,
            "id": run_id,
            "problem_set": problem_set["id"],
            "kind": kind,
            # Library problems are not judged against a swe-bench-tasks checkout.
            "tasks_commit": problem_set["source"].get("tasks_commit"),
            "instances": len(problem_set["instances"]),
            "model": model,
            "wallclock_min": wallclock_min or DEFAULT_WALLCLOCK_MIN[kind],
            "seed": seed,
            "created_at": int(time.time() * 1000),
            "target_dsh": str(target_dsh),
            "python": python,
            "providers": provider_versions,
            "contestants": [
                {
                    "name": c.name,
                    "preset": c.preset,
                    "setup": c.setup,
                    "goal_after_prompt": c.goal_after_prompt,
                    "patch_sha256": c.patch_sha256,
                    **({"swap_settings": c.swap_settings} if c.swap_settings else {}),
                    "watt_code_commit": version["watt_code_commit"],
                    "dirty": version["dirty"],
                    "target_dsh_commit": target_commit,
                }
                for c in loaded
            ],
        },
    )
    write_json(
        run_dir / "state.json",
        {
            "v": 1,
            "status": "created",
            "worker_pid": None,
            "pids": {},
            "homes": {},
            "current": None,
            "done": [],
            "excluded": [],
        },
    )
    return run_dir


def spawn_worker(run_dir: Path) -> int:
    """Start the worker detached; the page can come and go."""
    log = (run_dir / "worker.log").open("a", encoding="utf-8")
    process = subprocess.Popen(
        [sys.executable, "-m", "watt_bench.worker", str(run_dir)],
        cwd=BENCH,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    return process.pid


def order_for(names: list[str], seed: int, index: int) -> list[str]:
    """Who goes first alternates per problem, starting from the run's seed (R8)."""
    shift = (seed + index) % len(names)
    return names[shift:] + names[:shift]


def crashed_before_start(
    results: Path, instance: dict, contestant: str, order: int, reason: str
) -> dict:
    """A contestant whose DSH did not start still leaves a result: empty patch and log, judged as empty."""
    record = {
        "v": 1,
        "instance": instance["id"],
        "repo": instance["repo"],
        "contestant": contestant,
        "n": 1,
        "order": order,
        "ending": "crashed",
        "crash_reason": reason,
        "prompt_accepted_at": None,
        "ended_at": None,
        "last_call_end_at": None,
        "webhook_calls": [],
        "suspected_contamination": [],
        "session_id": None,
        "patch_bytes": 0,
    }
    results.mkdir(parents=True, exist_ok=True)
    (results / "patch.diff.gz").write_bytes(gzip.compress(b""))
    (results / "session.jsonl.gz").write_bytes(gzip.compress(b""))
    write_json(results / "attempt.json", record)
    return record


def prediction(run_dir: Path, instance_id: str, contestant: str) -> dict:
    """The prediction line of one attempt; no patch (a crash) is an empty patch (R15)."""
    patch_file = result_dir(run_dir, instance_id, contestant) / "patch.diff.gz"
    patch = (
        gzip.decompress(patch_file.read_bytes()).decode("utf-8", "replace")
        if patch_file.exists()
        else ""
    )
    return {
        "instance_id": instance_id,
        "model_name_or_path": contestant,
        "model_patch": patch,
    }


class Worker:
    def __init__(self, run_dir: Path) -> None:
        self.dir = run_dir
        self.run = read_json(run_dir / "run.json")
        self.state = read_json(run_dir / "state.json")
        self.problem_set = problem_sets.load(
            BENCH / "problem-sets" / f"{self.run['problem_set']}.json"
        )
        self.contestants = {
            c["name"]: contestants.load(BENCH / "contestants", c["name"])
            for c in self.run["contestants"]
        }
        self.dshes: dict[str, Dsh] = {}
        self.semantic: semantic.SemanticService | None = None
        self.crashes = dict.fromkeys(self.contestants, 0)
        # Attempts waiting to be judged. One judge thread takes them in order: judgings share the
        # judge host's tasks checkout and image builds, so they do not run side by side.
        self.judgments: queue.Queue[tuple[str, str] | None] = queue.Queue()
        self.judge_failures = 0
        self.lock = threading.Lock()

    @property
    def library(self) -> bool:
        """Library problems are prepared and judged their own way (R8, R11)."""
        return problem_sets.kind_of(self.problem_set) == "commit0"

    def log(self, message: str) -> None:
        print(time.strftime("%H:%M:%S"), message, flush=True)

    def save(self, **changes: object) -> None:
        with self.lock:
            self.state.update(changes)
            write_json(self.dir / "state.json", self.state)

    def stop_requested(self) -> bool:
        return (self.dir / "stop").exists()

    def dsh_for(self, name: str) -> Dsh:
        if name not in self.dshes:
            home = self.dir / "homes" / name
            patch = self.contestants[name].render_patch(
                self.dir / "snapshot", self.run["python"], str(Path.home() / ".dsh")
            )
            config = providers.load()
            plugins = providers.needed(config, self.run["model"])
            if plugins:
                # The run's provider plugins, the same for every contestant (not part of its patch).
                entries = providers.patch_entries(
                    plugins, self.dir / "snapshot" / "providers"
                )
                patch = contestants.with_entries(patch, entries)
                providers.link_state(config, plugins, home)
            dsh = Dsh.start(
                home, Path(self.run["target_dsh"]), patch, self.dir / f"dsh-{name}.log"
            )
            try:
                if (
                    self.semantic is not None
                    and self.contestants[name].setup == "watt-runtime"
                ):
                    # Before the contestant's first session (R16).
                    try:
                        self.semantic.register(dsh)
                    except DshError as error:
                        raise semantic.SemanticError(
                            f"registering the semantic service failed: {error}"
                        ) from None
                # The settings this run recorded, not the recipe as it is now: the report reads
                # run.json. A run recorded without them sets none.
                swap = next(
                    c for c in self.run["contestants"] if c["name"] == name
                ).get("swap_settings")
                if swap is not None:
                    # Before the contestant's first session, like the semantic service.
                    dsh.manage({"v": 2, "method": "setSwapSettings", "settings": swap})
            except BaseException:
                # Not kept: the next attempt starts and sets up a new instance.
                dsh.stop()
                raise
            self.dshes[name] = dsh
            self.save(
                pids={**self.state["pids"], name: dsh.process.pid},
                homes={**self.state["homes"], name: str(home)},
            )
        return self.dshes[name]

    def execute(self) -> str:
        names = [c["name"] for c in self.run["contestants"]]
        for index, instance in enumerate(self.problem_set["instances"]):
            if self.stop_requested():
                return "stopped"
            order = order_for(names, self.run["seed"], index)
            prepare = workdir.prepare_library if self.library else workdir.prepare
            works = {
                name: prepare(instance, self.dir / "work" / secrets.token_hex(4))
                for name in order
            }
            failed = {name: w.failed for name, w in works.items() if w.failed}
            if failed:
                for name, w in works.items():
                    kept_log = (
                        self.dir
                        / "excluded"
                        / instance["id"].replace("/", "__")
                        / f"{name}.log"
                    )
                    kept_log.parent.mkdir(parents=True, exist_ok=True)
                    if (w.root / "prepare.log").exists():
                        shutil.copy2(w.root / "prepare.log", kept_log)
                    shutil.rmtree(w.root, ignore_errors=True)
                self.save(
                    excluded=[
                        *self.state["excluded"],
                        {"instance": instance["id"], "reasons": failed},
                    ]
                )
                write_json(self.dir / "excluded.json", self.state["excluded"])
                self.log(f"{instance['id']}: excluded {failed}")
                continue
            for position, name in enumerate(order):
                if self.stop_requested():
                    return "stopped"
                self.save(
                    current={
                        "instance": instance["id"],
                        "contestant": name,
                        "started_at": int(time.time() * 1000),
                    }
                )
                try:
                    dsh = self.dsh_for(name)
                except DshError as error:
                    record = crashed_before_start(
                        result_dir(self.dir, instance["id"], name),
                        instance,
                        name,
                        position,
                        str(error),
                    )
                    shutil.rmtree(works[name].root, ignore_errors=True)
                else:
                    record = attempt.run_attempt(
                        dsh=dsh,
                        contestant=self.contestants[name],
                        instance=instance,
                        work=works[name],
                        order=position,
                        n=1,
                        model=self.run["model"],
                        wallclock_ms=self.run["wallclock_min"] * 60_000,
                        run_dir=self.dir,
                        results=result_dir(self.dir, instance["id"], name),
                        log=self.log,
                        should_stop=self.stop_requested,
                    )
                self.save(
                    current=None,
                    done=[
                        *self.state["done"],
                        {
                            "instance": instance["id"],
                            "contestant": name,
                            "ending": record["ending"],
                        },
                    ],
                )
                self.log(f"{instance['id']} {name}: {record['ending']}")
                if record["ending"] != "stopped":
                    # Judged right away, while the run goes on; an attempt cut off by a stop is not.
                    self.judgments.put((instance["id"], name))
                self.crashes[name] = (
                    self.crashes[name] + 1 if record["ending"] == "crashed" else 0
                )
                if self.crashes[name] >= MAX_CONSECUTIVE_CRASHES:
                    return "aborted"
                if self.stop_requested():
                    # Also when the stopped attempt was the last one: a stopped run is never judged.
                    return "stopped"
        return "stopped" if self.stop_requested() else "finished"

    def judge_attempts(self) -> None:
        """Judge each queued attempt alone (the official harness, or the library judge); None ends the queue."""
        while (item := self.judgments.get()) is not None:
            instance, name = item
            folder = result_dir(self.dir, instance, name)
            self.save(
                judging={
                    "instance": instance,
                    "contestant": name,
                    "started_at": int(time.time() * 1000),
                }
            )
            try:
                folder.mkdir(parents=True, exist_ok=True)
                if self.library:
                    # Counts only (R11); an attempt that left no src.tar.gz cannot be judged.
                    report = panda_link.library_judge(
                        self.problem_set,
                        instance,
                        folder / "src.tar.gz",
                        self.run["id"],
                        name,
                    )
                else:
                    (folder / "predictions.jsonl").write_text(
                        json.dumps(prediction(self.dir, instance, name)) + "\n"
                    )
                    report = panda_link.judge(
                        self.problem_set,
                        folder / "predictions.jsonl",
                        self.run["id"],
                        name,
                        instance,
                    )
                    write_json(folder / "judge-report.json", report)
                    panda_link.verdict(report, instance)
            except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                self.log(f"{instance} {name}: judging failed: {error}")
                (folder / "judge-error.txt").write_text(str(error))
                self.judge_failures += 1
            else:
                write_json(folder / "judge.json", report)
                self.log(f"{instance} {name}: judged")
            self.after_judged(instance)
            self.save(judging=None)

    def after_judged(self, instance: str) -> None:
        """Once every contestant's attempt at a problem is judged: if nobody solved it and its gold
        patch is not known on this commit, judge the gold patch with the same image; then drop the image."""
        folders = [result_dir(self.dir, instance, name) for name in self.contestants]
        if not all(
            (f / "judge.json").exists() or (f / "judge-error.txt").exists()
            for f in folders
        ):
            return
        if self.library:
            # No gold check: the reference pass set is part of every library judging (R12, R13).
            panda_link.remove_library_image(instance)
            return
        commit = self.problem_set["source"]["tasks_commit"]
        solved = any(
            instance in read_json(f / "judge.json", {}).get("resolved_ids", [])
            for f in folders
        )
        try:
            if not solved and not gold.known(gold.load(), instance, commit):
                self.save(
                    judging={
                        "instance": instance,
                        "contestant": "gold",
                        "started_at": int(time.time() * 1000),
                    }
                )
                resolved = panda_link.gold_resolved(self.problem_set, instance)
                gold.record(instance, commit, resolved)
                self.log(f"{instance}: gold patch {'passes' if resolved else 'fails'}")
        except (RuntimeError, OSError, subprocess.SubprocessError) as error:
            self.log(f"{instance}: gold check failed: {error}")
        finally:
            panda_link.remove_image(instance)

    def start_semantic(self) -> None:
        """The run's own semantic service, when a watt-code contestant takes part (R16)."""
        if not any(c.setup == "watt-runtime" for c in self.contestants.values()):
            return
        self.semantic = semantic.SemanticService()
        self.semantic.start(self.dir, semantic.config_dir())
        self.save(pids={**self.state["pids"], "semantic": self.semantic.process.pid})
        self.run["semantic_model"] = self.semantic.reading_model()
        write_json(self.dir / "run.json", self.run)

    def shutdown(self) -> None:
        for dsh in self.dshes.values():
            dsh.stop()
        if self.semantic is not None:
            self.semantic.stop()

    def main(self) -> int:
        self.save(status="running", worker_pid=os.getpid())
        judge = threading.Thread(target=self.judge_attempts)
        judge.start()
        try:
            self.start_semantic()
            outcome = self.execute()
        except semantic.SemanticError as error:
            # Never run on without the service: the comparison would not be the one asked for.
            self.log(f"aborted: {error}")
            self.save(abort_reason=str(error))
            outcome = "aborted"
        finally:
            self.shutdown()
            self.judgments.put(None)
        # Attempts finished before a stop are still judged; the run's status says it was stopped.
        self.save(status="judging" if outcome == "finished" else outcome)
        judge.join()
        if outcome == "finished":
            self.save(
                status="judge-failed" if self.judge_failures else "done",
                judge_error=f"{self.judge_failures} attempts could not be judged"
                if self.judge_failures
                else None,
            )
        return 0


def mark_interrupted(run_dir: Path) -> bool:
    """When the recorded worker is gone mid-run: mark the run interrupted and stop its DSHes and runtimes (R18)."""
    state = read_json(run_dir / "state.json", {})
    if state.get("status") not in ("running", "judging"):
        return False
    pid = state.get("worker_pid")
    if pid and worker_alive(pid, run_dir):
        return False
    for home in state.get("homes", {}).values():
        stop_home(Path(home))
    for leader in state.get("pids", {}).values():
        # After a reboot or long pause the recorded group id may belong to someone else now.
        if group_belongs_to(leader, str(run_dir)):
            stop_group(leader)
    # The attempt in progress had a working directory (repo + venv); nobody will collect it now.
    shutil.rmtree(run_dir / "work", ignore_errors=True)
    state["current"] = None
    state["status"] = "interrupted"
    write_json(run_dir / "state.json", state)
    return True


def request_stop(run_dir: Path) -> None:
    """The worker sees the stop file, ends the current attempt and shuts its DSHes down; kept attempts stay."""
    (run_dir / "stop").touch()


def worker_alive(pid: int, run_dir: Path) -> bool:
    """The recorded worker is running, and it is this run's worker, not a process that reused its pid."""
    if not alive(pid):
        return False
    command = subprocess.run(
        ["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True
    ).stdout
    return str(run_dir) in command


def alive(pid: int) -> bool:
    try:
        # The page server starts workers; a dead one stays a zombie (and answers kill 0) until reaped.
        if os.waitpid(pid, os.WNOHANG)[0] == pid:
            return False
    except ChildProcessError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


if __name__ == "__main__":
    raise SystemExit(Worker(Path(sys.argv[1])).main())
