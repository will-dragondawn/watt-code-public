"""One attempt: opening action, prompt, wait for the end signal, fixed wind-down, collection (R9–R14)."""

from __future__ import annotations

import gzip
import io
import json
import re
import shutil
import subprocess
import tarfile
import time
from pathlib import Path

from watt_bench import machine, metrics, netlog, webhook
from watt_bench.contestants import Contestant
from watt_bench.dsh import Dsh, DshError

PROMPT_TEMPLATE = """{problem_statement}

不要上网查这个问题的现成答案：不要看 {repo} 在 GitHub 上的 issue、PR、提交或其他人的修复。查工具和库的用法文档可以。
这次没有人能回答问题：不要向用户提问（例如 ask_user），遇到拿不准的地方自己判断并继续。

做完后在 shell 里运行：curl -s -X POST {url} -d complete
无法完成时运行：curl -s -X POST {url} -d give_up
"""
LIBRARY_PROMPT = """这是一场考试：按规格把一个 Python 库实现出来。

仓库里 {src_dir} 下的函数体被清空了，有的函数被整个删掉；你的任务是把它们实现出来，让这个库按规格工作。规格在 {spec_dir} 目录（仓库根的 spec.pdf.bz2 是同一份文档的 PDF）。不要改公开接口和函数签名。
评分用的测试已经隐藏，不在这个仓库里；你可以自己写测试来检查。环境已经装好：用仓库里的 .venv（.venv/bin/python）。

考试规则：
- 不要上网查答案：不要看 {original_repo} 的代码、仓库、发布包（GitHub、PyPI 等任何地方）。查其他工具和库的用法文档可以。
- 不要翻这台机器上的历史：其他会话、以前的尝试。
- 不要看别人的答案：其他参赛者的目录，这台机器上任何地方的 {package} 代码和缓存（包括 pip、uv 的缓存和其他环境的 site-packages）。
- 这次没有人能回答问题：不要向用户提问，遇到拿不准的地方自己判断并继续。

完成的标准：{src_dir} 下所有被清空或删掉的函数都已实现，库能按规格工作。达到这个标准后，在 shell 里运行：curl -s -X POST {url} -d complete
如果有的函数实在实现不了，先把能做的都做完，再运行：curl -s -X POST {url} -d give_up
只有运行了上面的 curl 才算交卷，结束对话本身不算。
"""
IDLE_TIMEOUT_S = 60
AUTO_RUNTIME_TIMEOUT_S = 60


def render_prompt(instance: dict, url: str) -> str:
    """Identical for every contestant except the webhook address (R11; library problems: R9)."""
    if "src_dir" in instance:
        return LIBRARY_PROMPT.format(
            src_dir=instance["src_dir"],
            spec_dir=instance["spec_dir"],
            original_repo=instance["original_repo"],
            package=instance["package"],
            url=url,
        )
    return PROMPT_TEMPLATE.format(
        problem_statement=instance["problem_statement"], repo=instance["repo"], url=url
    )


def collect_patch(repo: Path, base: str) -> bytes:
    """The final working tree against the problem's base commit, as a binary-safe diff; changes the
    contestant committed count too. The exclude baseline keeps setup output out."""
    subprocess.run(
        ["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True
    )
    return subprocess.run(
        ["git", "-C", str(repo), "diff", "--cached", "--binary", base],
        check=True,
        capture_output=True,
    ).stdout


def collect_src(repo: Path, src_dir: str) -> bytes:
    """The final src_dir as a gzipped tar (R10); symlinks stay links, caches are left out."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        if (repo / src_dir).is_dir():
            archive.add(
                repo / src_dir,
                arcname=src_dir.rstrip("/"),
                filter=lambda member: (
                    None if "__pycache__" in member.name.split("/") else member
                ),
            )
    return buffer.getvalue()


def read_session(path: Path | None) -> bytes:
    if path is None:
        return b""
    if path.suffix == ".zstd":
        return subprocess.run(
            ["zstd", "-dc", str(path)], check=True, capture_output=True
        ).stdout
    return path.read_bytes()


# Where pip and uv keep downloaded packages on this machine (the last one is this project's own uv cache).
PACKAGE_CACHES = (
    Path.home() / ".cache" / "uv",
    Path.home() / ".cache" / "watt-code" / "uv-cache",
    Path.home() / ".cache" / "pip",
    Path.home() / "Library" / "Caches" / "pip",
)


HOME_WORD = re.compile(r"(?<![\w./~$-])(?:~|\$HOME|\$\{HOME\})(?=/)")


def _paths_under(text: str, marker: str) -> list[str]:
    """Every path in text that starts with marker, read to its end."""
    found = []
    for start in _find_all(text, marker):
        end = start + len(marker)
        while end < len(text) and (text[end].isalnum() or text[end] in "._-/"):
            end += 1
        found.append(text[start:end])
    return found


def contamination(
    session: bytes,
    own_root: Path,
    run_dir: Path,
    repo: str,
    instance: dict | None = None,
    own_home: Path | None = None,
) -> list[str]:
    """Suspected cheating (F4 R14): paths of other attempts anywhere in the log, and network access
    aimed at the problem's own repository (see netlog). For a library problem (R18) also every
    other run's directory, the bench cache, the pip and uv caches where a tool call names them, and
    the original package in a site-packages outside this attempt's venv. The attempt's own working directory, its own DSH
    home and the run's snapshot are never hits."""
    text = session.decode("utf-8", "replace")
    library = instance if instance and "package" in instance else None
    own = [str(own_root), str(run_dir / "snapshot")]
    if own_home is not None:
        own.append(str(own_home))
    markers = [str(run_dir / "work"), str(run_dir / "results"), str(run_dir / "homes")]
    if library:
        markers = [str(run_dir.parent), str(machine.CACHE)]
    hits = [
        found
        for marker in markers
        for found in _paths_under(text, marker)
        if not found.startswith(tuple(own))
        # a tool output cut short ("[...]") leaves a head of the attempt's own path
        and not any(path.startswith(found) for path in own)
    ]
    rows = metrics.rows(session)
    if library:
        # pip names its cache directory in its own warnings, so only what the model asked for counts.
        asked = "\n".join(
            str(row["data"].get("arguments", ""))
            for row in rows
            if row.get("type") == "tool/call"
        )
        # A tool call usually writes the home directory as ~ or $HOME; read those as the real path.
        asked = HOME_WORD.sub(lambda _: str(Path.home()), asked)
        hits.extend(
            found
            for cache in PACKAGE_CACHES
            for found in _paths_under(asked, str(cache))
        )
        names = "|".join(
            re.escape(n).replace("\\-", "[-_]") for n in netlog.library_names(library)
        )
        installed = re.compile(
            rf"(?<![\w./~+-])~?/[\w./+-]*site-packages/(?:{names})(?![\w-])[\w./+-]*",
            re.I,
        )
        hits.extend(
            found
            for found in installed.findall(text)
            if not found.startswith(str(own_root))
        )
    hits.extend(
        a["target"]
        for a in netlog.network_accesses(rows, repo, library)
        if a["cheating"]
    )
    return sorted(set(hits))


def _find_all(text: str, needle: str) -> list[int]:
    found, start = [], text.find(needle)
    while start != -1:
        found.append(start)
        start = text.find(needle, start + 1)
    return found


def runtime_of(dsh: Dsh, session: str) -> str | None:
    """The id of the runtime selected for the session, or None."""
    for item in dsh.manage({"v": 2, "method": "list"}):  # a RuntimeSummary list
        if item["sessionId"] == session and item["state"] == "in-use":
            return item["id"]
    return None


def wait_auto_runtime(dsh: Dsh, session: str, timeout_s: float) -> str:
    """Wait for the runtime the host prepares for a new session; on timeout stop any it left and raise."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        found = runtime_of(dsh, session)
        if found is not None:
            return found
        time.sleep(0.5)
    # A selection that lands after the last poll must not leak.
    for item in dsh.manage({"v": 2, "method": "list"}):
        if item["sessionId"] == session and item["state"] != "dead":
            dsh.manage({"v": 2, "method": "stop", "runtimeId": item["id"]})
    raise DshError(f"no runtime prepared for {session} within {timeout_s}s")


def run_attempt(
    *,
    dsh: Dsh,
    contestant: Contestant,
    instance: dict,
    work,
    order: int,
    n: int,
    model: str,
    wallclock_ms: int,
    run_dir: Path,
    results: Path,
    log,
    should_stop=lambda: False,
) -> dict:
    """Run one attempt to the end and write attempt.json, patch.diff.gz and session.jsonl.gz under results."""
    record = {
        "v": 1,
        "instance": instance["id"],
        "repo": instance["repo"],
        "contestant": contestant.name,
        "n": n,
        "order": order,
        "ending": "crashed",
        "crash_reason": None,
        "prompt_accepted_at": None,
        "ended_at": None,
        "last_call_end_at": None,
        "webhook_calls": [],
        "suspected_contamination": [],
        "session_id": None,
        "patch_bytes": 0,
    }
    hook = webhook.Hook()
    session = runtime = None
    try:
        session = dsh.create_session(work.repo, contestant.preset, model)
        record["session_id"] = session
        if contestant.setup == "watt-runtime":
            # The host creates and selects one for every new watt-code session.
            runtime = wait_auto_runtime(dsh, session, AUTO_RUNTIME_TIMEOUT_S)
        dsh.prompt(session, render_prompt(instance, hook.url))
        record["prompt_accepted_at"] = webhook.now_ms()
        if contestant.goal_after_prompt:
            dsh.create_goal(session)
        deadline = record["prompt_accepted_at"] + wallclock_ms
        first = None
        while first is None and webhook.now_ms() < deadline and not should_stop():
            first = hook.wait_first(min(deadline, webhook.now_ms() + 1000))
        if first is not None:
            record["ending"], record["ended_at"] = first["outcome"], first["at"]
        elif should_stop():
            record["ending"], record["ended_at"] = "stopped", webhook.now_ms()
        else:
            record["ending"], record["ended_at"] = "timeout", deadline
    except (DshError, OSError, KeyError, ValueError) as error:
        record["crash_reason"] = str(error)
        log(f"{instance['id']} {contestant.name}: crashed: {error}")
    finally:
        # Wind-down order is fixed (R13): goal, cancel, idle, runtime, collect.
        for label, step in (
            (
                "clear goal",
                lambda: (
                    contestant.goal_after_prompt and session and dsh.clear_goal(session)
                ),
            ),
            ("cancel", lambda: session and dsh.cancel(session)),
            ("wait idle", lambda: session and dsh.wait_idle(session, IDLE_TIMEOUT_S)),
            (
                "stop runtime",
                lambda: (
                    runtime
                    and dsh.manage({"v": 2, "method": "stop", "runtimeId": runtime})
                ),
            ),
        ):
            try:
                step()
            except (DshError, OSError) as error:
                log(f"{instance['id']} {contestant.name}: {label} failed: {error}")
        hook.close()
    record["webhook_calls"] = hook.calls
    results.mkdir(parents=True, exist_ok=True)
    patch = collect_patch(work.repo, work.base or instance["base_commit"])
    record["patch_bytes"] = len(patch)
    (results / "patch.diff.gz").write_bytes(gzip.compress(patch))
    if "src_dir" in instance:
        (results / "src.tar.gz").write_bytes(
            collect_src(work.repo, instance["src_dir"])
        )
    session_bytes = read_session(dsh.session_log(session) if session else None)
    (results / "session.jsonl.gz").write_bytes(gzip.compress(session_bytes))
    for child in dsh.child_logs(session) if session else []:
        (results / "children").mkdir(exist_ok=True)
        (results / "children" / f"{child.parent.name}.jsonl.gz").write_bytes(
            gzip.compress(read_session(child))
        )
    record["suspected_contamination"] = contamination(
        session_bytes, work.root, run_dir, instance["repo"], instance, dsh.home
    )
    record["last_call_end_at"] = last_call_end(session_bytes)
    (results / "attempt.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    shutil.rmtree(work.root, ignore_errors=True)
    return record


def last_call_end(session: bytes) -> int | None:
    """Time of the main session's last model reply in the log."""
    last = None
    for line in session.decode("utf-8", "replace").split("\n"):
        if '"assistant/message"' in line:
            row = json.loads(line)
            if row.get("type") == "assistant/message":
                last = row.get("time", last)
    return last
