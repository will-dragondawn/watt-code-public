# F6 草图

参照：Claude Code（压缩后把 transcript 文件路径交给模型，用现成的读文件和搜索工具查）；F5 的 `packages/dsh-plugin/src/swap-ledger.ts`（`foldLedger`、`Cycle.swapped`、`Ledger.lastSwapSeq`、`isPlaceholder`、`userSourceKind`）、`swap.ts`（`placeholderText` 的六位补零）、`index.ts`（`agent/pre-step` 监听）；本仓库 `runtime-manager.ts`（`runtimeDir(id)`、`boundRuntime(sessionId)`、`noteLauncher`、启动参数 `--log-dir`）、`packages/runtime/watt_code_runtime/server.py`（`runtime_dir`、往 `cell.namespace` 绑定名字）、`files.py`（临时文件加 `os.replace` 的原子写）；目标 DSH 39163dd `packages/llm/llm/src/types.ts`（`TextBlock`、`ReasoningBlock`、`ToolCallBlock.arguments` 是原始 JSON 字符串）、`message.ts`（`ToolResultMessage.isError`）。

## 文件长什么样

```
swapped-out messages through event 412
===== cycle 000000 =====
--- user ---
Fix the timeout bug in fetch(). Do not touch tests/legacy/.
===== cycle 000001 =====
--- assistant ---
[reasoning]
The bug report mentions fetch(); find it first.
I'll look at the fetch function first.
[call execute_code]
r = sh(r'''rg -n 'def fetch' src''')
show_to_llm(r.stdout, size=800)
--- tool ---
src/net.py:41:def fetch(url, timeout=None):
===== cycle 000002 =====
--- assistant ---
[call wait]
waiting for the test run
--- tool (error) ---
No background job is running; continue the task or finish with complete or give_up.
--- user (watt-code-steer) ---
Continue using execute_code, or finish with complete or give_up.
```

## 渲染（纯函数，不依赖 DSH 运行时）

```ts
// packages/dsh-plugin/src/swapped-out.ts
import type { SessionEventLike } from './swap-ledger.js'

export const SWAPPED_OUT_FILE = 'swapped-out.txt'

/** The file's first line for a log whose latest swap by this plugin is at `lastSwapSeq`. */
export function swappedOutHeader(lastSwapSeq: number): string { ... }
// `swapped-out messages through event ${lastSwapSeq}`

/** The whole file text for this log; undefined when the log holds no swap by this plugin. */
export function renderSwappedOut(events: readonly SessionEventLike[]): string | undefined { ... }
```

`renderSwappedOut`：
- `ledger = foldLedger(events)`；`ledger.lastSwapSeq === null` → `undefined`。
- 第一行 `swappedOutHeader(ledger.lastSwapSeq)`。
- 对 `ledger.cycles` 里 `swapped === true` 的 cycle，按 `index` 升序：一行 `===== cycle ${六位补零的 index} =====`，然后按 `cycle.seqs` 的顺序写每个事件。`seqs` 里本来就没有占位消息（F5 的折叠规则）。
- 事件的消息体：`user/message` 是 `event.data` 本身（`content`、`source`）；`assistant/message` 和 `tool/result` 是 `event.data.message`（`content`、`toolCallId`、`isError`）。这是 F5 代码里 `userSourceKind`、`toolCallIds`、`toolResultId` 已经在用的形状。
- 头行：`user/message` → `--- user ---`，`source.kind` 是字符串且不等于 `'user'` 时 `--- user (${kind}) ---`；`assistant/message` → `--- assistant ---`；`tool/result` → `--- tool ---`，`isError === true` 时 `--- tool (error) ---`。
- 内容块按数组顺序：`text` → 它的 `text`；`reasoning` → 一行 `[reasoning]` 再写 `text`；`tool-call` → 一行 `[call ${name}]`，然后 `arguments` 能解析成“恰好一个键、值是字符串”的 JSON 对象时写那个字符串，否则写 `arguments` 原文；其他 `type` → 一行 `[${type}]`。`content` 不是数组的消息只写头行。
- 每一段文字末尾没有 `\n` 就补一个；空字符串不写行。不做任何截断、转义或缩进。
- 同一份日志永远得到同一个字符串。

## 写入（宿主）

```ts
// packages/dsh-plugin/src/swapped-out.ts
/**
 * Bring `<dir>/swapped-out.txt` up to date with the log. Resolves to null when
 * the file is current, was rewritten, or the log holds no swap; resolves to a
 * one-line reason when the check or the write failed. Never throws.
 */
export async function syncSwappedOut(events: readonly SessionEventLike[], dir: string): Promise<string | null> { ... }

// packages/dsh-plugin/src/runtime-service.ts，RuntimeService 增加：
/** R6–R8 for one session: resolves once the file is current or the failure is in the launcher log. */
syncSwappedOut(sessionId: string, events: readonly SessionEventLike[]): Promise<void>

// packages/dsh-plugin/src/runtime-manager.ts，RuntimeManager 增加：
/** The directory of the runtime this session is bound to; undefined when it has none. */
runtimeDirOf(sessionId: string): string | undefined
```

- `syncSwappedOut(events, dir)`：`lastSwapSeq = foldLedger(events).lastSwapSeq`；为 null → 返回 null，不碰磁盘。读 `<dir>/swapped-out.txt` 的第一行（只读到第一个换行为止）；等于 `swappedOutHeader(lastSwapSeq)` → 返回 null，不渲染。否则才调用 `renderSwappedOut(events)`，把结果写到同目录的 `swapped-out.txt.tmp`（名字固定：一个 runtime 目录只属于一个会话，写的一方只有这一处；写失败留下的那一个文件下次会被覆盖，不需要清理逻辑），再 `rename` 成 `swapped-out.txt`。任何一步抛错（“文件不存在”以外的读错误、写错误、改名错误）→ 返回 `swapped-out.txt: <错误信息>`。
- `RuntimeService.syncSwappedOut(sessionId, events)`：`dir = manager.runtimeDirOf(sessionId)`；`undefined` → 什么都不做；否则以它调用上面的函数，结果不是 null 就 `manager.noteLauncher(sessionId, line)`。自己不抛错。
- `index.ts` 的 `agent/pre-step` 监听里，紧接现有的 `swapBeforeStep(...)` 之后加一行：`await ctx.wattCodeRuntime.syncSwappedOut(sessionId, payload.agent.session.snapshotEvents())`，然后才是 `await next()`。`swapBeforeStep` 抛 `SwapStuckError` 时走不到这一行，这是对的：那一轮不再发请求。
- 调用路径只有这一条。没有定时器、没有文件监听、没有 runtime 侧的写入。

错误分类：`renderSwappedOut` 对合法日志不抛错；`syncSwappedOut` 把一切失败变成 launcher 日志里的一行，这一步照常进行。模型读一个还不存在的文件，得到的是 F3 现有的模型可见 `FileNotFoundError`，不另加提示。

## runtime 里的名字

```py
# packages/runtime/watt_code_runtime/server.py，Server.__init__ 里现有绑定旁边
SWAPPED_OUT_FILE = "swapped-out.txt"   # same literal as the host's SWAPPED_OUT_FILE
self.cell.namespace["SWAPPED_OUT"] = pathlib.Path(runtime_dir, SWAPPED_OUT_FILE)
```

`runtime_dir` 是现有的 `os.path.dirname(journal.current_path)`，即宿主传入的 `--log-dir`。两边各有一个文件名字面量，AC-4 断言它们相等。

## system prompt 新增的一节（逐字，接在 `# RULES` 之后）

```
# SWAPPED-OUT CONTEXT
In a long conversation the oldest messages are replaced by a line that starts with "[context swapped out: cycles". Their original text is in the file SWAPPED_OUT (a predefined pathlib.Path): oldest first, each cycle under a line like "===== cycle 000012 =====". The file does not exist before the first swap.
Before you rely on anything from those cycles (a requirement the user stated, an approach already tried, an earlier result), look it up in that file instead of going from memory. Search it with rg, then read around a hit with read_file.
    import shlex
    r = sh(r'''rg -n -i 'legacy' ''' + shlex.quote(str(SWAPPED_OUT)))
    show_to_llm(r.stdout or r.stderr, size=1500)
```

例子显示 `r.stdout or r.stderr`：文件还不存在时 `rg` 的标准输出是空的，错误在 `stderr`，只显示 `stdout` 会让模型把“文件不存在”看成“没搜到”。`read_file` 接受绝对路径（`files.py` 用 `os.path.join(session_root, path)`，绝对路径原样生效），所以能直接读 `SWAPPED_OUT`。

## 明确不做
新的 SDK 函数或模型可见工具；runtime 协议的任何改动；execute 帧里传路径；按会话存放的文件；追加写；内存里记“上次写到哪”；临时文件的清理逻辑；runtime 侧生成或校验文件；文件监听或定时同步；正文被改后的修复；对文件大小的上限或轮转；界面改动；占位文字、`swapBeforeStep` 签名和 F5 其他已定接口的改动。
