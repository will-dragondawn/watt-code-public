"""Comparison packages: one problem, every contestant's run, readable from coarse to fine.

Meant to be handed to an agent that asks where the tokens went and why one
contestant spent fewer. Layout of the zip:

  README.md                    how to read; one line per contestant
  summary.json                 the same numbers, machine-readable
  <contestant>/overview.md     totals, then one line per step: time, context, output, growth, what it did
  <contestant>/system-prompt.md
  <contestant>/tools.json      tool definitions as sent
  <contestant>/steps/NNN.md    one model call: what was newly sent (the increment since the
                               previous call) and what came back, in full
  <contestant>/patch.diff
"""

from __future__ import annotations

import gzip
import io
import json
import zipfile
from pathlib import Path

from watt_bench import metrics, worker

SUMMARY_WIDTH = 90

README = """# 对比包：{instance}

同一道题、同一个模型（{model}）。目的：看 token 花在哪里，以及一方更省是因为流程更好，还是只是工具和提示词的写法不同。

## 参赛者

| 参赛者 | 结束方式 | 官方判分 | 步数 | 总 token | 峰值 context | 缓存命中 | 用时 |
|---|---|---|---|---|---|---|---|
{rows}

## 怎么读（从粗到细）

1. `<参赛者>/overview.md`：汇总，然后每步一行——从发题起的时间、这次调用的 context、output、比上一步多了多少、这一步做了什么。
2. 想细看某一步，打开 `<参赛者>/steps/<步号>.md`：这次调用**新发出**的内容（相对上一次调用的增量：工具结果、注入的通知或用户消息；第 1 步还有题目消息）和**收到**的内容（思考、回复、工具调用），全文不截断。
3. `<参赛者>/system-prompt.md` 和 `<参赛者>/tools.json`：每次调用都带着的固定部分。
4. `<参赛者>/patch.diff`：最终改动。

说明：context = input + cache read + cache write（DSH 会话日志里每次调用的 usage）。总 token 含子代理和上下文压缩的调用，这些调用不在步骤里。
"""


def _blocks(message: dict) -> list[dict]:
    return [b for b in (message or {}).get("content", []) if isinstance(b, dict)]


def _text(message: dict) -> str:
    return "".join(
        b.get("text", "") for b in _blocks(message) if b.get("type") == "text"
    )


def _fence(text: str, lang: str = "") -> str:
    ticks = "````" if "```" in text else "```"
    return f"{ticks}{lang}\n{text}\n{ticks}"


def _one_line(text: str) -> str:
    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    return line if len(line) <= SUMMARY_WIDTH else line[: SUMMARY_WIDTH - 1] + "…"


def _arguments(block: dict) -> tuple[str, str]:
    """(display body, code-fence language) of one tool call's arguments."""
    raw = block.get("arguments", "")
    raw = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
    try:
        parsed = json.loads(raw)
    except ValueError:
        return raw, ""
    if (
        isinstance(parsed, dict)
        and len(parsed) == 1
        and isinstance(next(iter(parsed.values())), str)
    ):
        key, value = next(iter(parsed.items()))
        return value, "python" if key == "code" else "text"
    return json.dumps(parsed, ensure_ascii=False, indent=1), "json"


def _context(usage: dict) -> int:
    return (
        usage.get("inputTokens", 0)
        + usage.get("cacheReadTokens", 0)
        + usage.get("cacheWriteTokens", 0)
    )


def steps(rows: list[dict]) -> list[dict]:
    """Model calls in order, each with the messages added since the previous call and its reply."""
    found, pending = [], []
    for row in rows:
        kind = row.get("type")
        if kind == "user/message":
            data = row.get("data") or {}
            pending.append(
                (
                    "用户侧消息",
                    _text(data) or json.dumps(data.get("content"), ensure_ascii=False),
                )
            )
        elif kind == "tool/result":
            message = (row.get("data") or {}).get("message") or {}
            label = "工具结果（出错）" if message.get("isError") else "工具结果"
            pending.append((label, _text(message)))
        elif kind == "assistant/message":
            data = row.get("data") or {}
            found.append(
                {
                    "time": row.get("time"),
                    "usage": data.get("usage", {}),
                    "sent": pending,
                    "blocks": _blocks(data.get("message")),
                }
            )
            pending = []
    return found


def _summary(block: dict) -> str:
    """One line for the overview: the call's main string argument, else its arguments as compact JSON."""
    body, lang = _arguments(block)
    if lang != "json":
        return _one_line(body)
    parsed = json.loads(body)
    if isinstance(parsed, dict):
        for key in (
            "command",
            "code",
            "cmd",
            "path",
            "file_path",
            "pattern",
            "query",
            "url",
        ):
            if isinstance(parsed.get(key), str):
                return _one_line(parsed[key])
    return _one_line(json.dumps(parsed, ensure_ascii=False))


def _what(blocks: list[dict]) -> str:
    calls = [b for b in blocks if b.get("type") == "tool-call"]
    if calls:
        return "；".join(f"`{b.get('name')}` {_summary(b)}" for b in calls)
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    return f"回复：{_one_line(text)}" if text.strip() else "（只有思考）"


def overview(attempt: dict, calls: list[dict], solved: bool | None, run: dict) -> str:
    m = attempt["metrics"]
    prompt_at = attempt.get("prompt_accepted_at") or 0
    solved_text = "做对" if solved else "没做对" if solved is False else "未判分"
    lines = [
        f"# {attempt['instance']} · {attempt['contestant']} · 概览",
        "",
        f"结束方式 {attempt['ending']} · 官方判分 {solved_text} · 模型 {run.get('model')} · 用时 {m['wall_ms'] / 1000:.0f} 秒",
        "",
        f"主 agent {m['calls_main']} 次调用（含子代理、压缩共 {m['calls_total']} 次）· 总 token {m['tokens_total']} · 输出 {m['output_tokens']}"
        f" · 峰值 context {m['context_peak']} · 缓存命中 {m['cache_hit']:.0%}",
        "",
        "| 步 | 时间 | context | output | 增长 | 新发出 | 做了什么 |",
        "|---|---|---|---|---|---|---|",
    ]
    previous = 0
    for n, call in enumerate(calls, 1):
        context = _context(call["usage"])
        sent = sum(len(text) for _, text in call["sent"])
        lines.append(
            f"| [{n}](steps/{n:03d}.md) | +{((call['time'] or prompt_at) - prompt_at) / 1000:.0f}s | {context} |"
            f" {call['usage'].get('outputTokens', 0)} | {context - previous:+d} | {sent} 字 | {_what(call['blocks'])} |"
        )
        previous = context
    return "\n".join(lines) + "\n"


def step_file(n: int, call: dict, prompt_at: int) -> str:
    usage = call["usage"]
    lines = [
        f"# 第 {n} 步 · +{((call['time'] or prompt_at) - prompt_at) / 1000:.0f} 秒",
        "",
        f"context {_context(usage)}（input {usage.get('inputTokens', 0)} / cache read {usage.get('cacheReadTokens', 0)}"
        f" / cache write {usage.get('cacheWriteTokens', 0)}）· output {usage.get('outputTokens', 0)}",
        "",
        "## 新发出（相对上一次调用的增量）",
        "",
    ]
    if not call["sent"]:
        lines += ["（无：上一步的回复之后直接再次调用）", ""]
    for label, text in call["sent"]:
        lines += [f"### {label}（{len(text)} 字）", "", _fence(text, "text"), ""]
    lines += ["## 收到", ""]
    for block in call["blocks"]:
        kind = block.get("type")
        if kind == "reasoning" and block.get("text"):
            lines += [
                f"### 思考（{len(block['text'])} 字）",
                "",
                _fence(block["text"], "text"),
                "",
            ]
        elif kind == "text" and block.get("text", "").strip():
            lines += [
                f"### 回复（{len(block['text'])} 字）",
                "",
                _fence(block["text"], "text"),
                "",
            ]
        elif kind == "tool-call":
            body, lang = _arguments(block)
            lines += [
                f"### 工具调用 `{block.get('name')}`（{len(body)} 字）",
                "",
                _fence(body, lang),
                "",
            ]
    return "\n".join(lines)


def problem_package(
    run_dir: Path, run: dict, instance: str, found: list[dict], judged: dict
) -> bytes:
    mine = [a for a in found if a["instance"] == instance]
    buffer = io.BytesIO()
    summary, rows = [], []
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for attempt in mine:
            name = attempt["contestant"]
            folder = worker.result_dir(run_dir, instance, name)
            session = metrics.rows(
                gzip.decompress((folder / "session.jsonl.gz").read_bytes())
            )
            patch_file = folder / "patch.diff.gz"
            patch = (
                gzip.decompress(patch_file.read_bytes()).decode("utf-8", "replace")
                if patch_file.exists()
                else ""
            )
            report = judged.get(name)
            solved = (
                None
                if report is None or instance not in report["judged_ids"]
                else instance in report["resolved_ids"]
            )
            calls = steps(session)
            prompt_at = attempt.get("prompt_accepted_at") or 0
            archive.writestr(
                f"{name}/overview.md", overview(attempt, calls, solved, run)
            )
            for n, call in enumerate(calls, 1):
                archive.writestr(
                    f"{name}/steps/{n:03d}.md", step_file(n, call, prompt_at)
                )
            system = next(
                (r for r in session if r.get("type") == "system/message"), None
            )
            if system:
                text = _text((system.get("data") or {}).get("message"))
                archive.writestr(
                    f"{name}/system-prompt.md",
                    f"# 系统提示词（{len(text)} 字）\n\n{_fence(text, 'text')}\n",
                )
            header = next(
                (r for r in session if r.get("type") == "request/header"), None
            )
            tools = (
                ((header or {}).get("data") or {}).get("header", {}).get("tools", [])
            )
            archive.writestr(
                f"{name}/tools.json", json.dumps(tools, ensure_ascii=False, indent=1)
            )
            archive.writestr(f"{name}/patch.diff", patch)
            m = attempt["metrics"]
            solved_text = (
                "做对" if solved else "没做对" if solved is False else "未判分"
            )
            rows.append(
                f"| [{name}]({name}/overview.md) | {attempt['ending']} | {solved_text} | {len(calls)} | {m['tokens_total']}"
                f" | {m['context_peak']} | {m['cache_hit']:.0%} | {m['wall_ms'] / 1000:.0f} 秒 |"
            )
            summary.append(
                {
                    "contestant": name,
                    "ending": attempt["ending"],
                    "solved": solved,
                    "steps": len(calls),
                    **{k: v for k, v in m.items() if k != "curve"},
                }
            )
        archive.writestr(
            "README.md",
            README.format(
                instance=instance, model=run.get("model"), rows="\n".join(rows)
            ),
        )
        archive.writestr(
            "summary.json",
            json.dumps(
                {
                    "run": run.get("id"),
                    "model": run.get("model"),
                    "instance": instance,
                    "contestants": summary,
                },
                ensure_ascii=False,
                indent=1,
            ),
        )
    return buffer.getvalue()
