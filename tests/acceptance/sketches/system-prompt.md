# System prompt 收口与修剪：草图

边界上的文字和签名是定稿，实现逐字照搬；边界内用大白话。

## 1. 模型可见文字（逐字）

### `SYSTEM_PROMPT`（`packages/dsh-plugin/src/index.ts`）

下面代码块的内容就是整段 prompt。其中五个函数的 stub（从签名行到下一个空行之前）分别就是 `SH_DOC`、`SH_BG_DOC`、`READ_FILE_DOC`、`WRITE_FILE_DOC`、`EDIT_FILE_DOC`。TypeScript 和 Python 两处各存一份文字，由测试对照本草图逐字比对（沿用 file-tools 的做法）。

````text
# COMMAND CENTER
`execute_code` runs Python in a persistent runtime: variables, imports and functions stay defined across calls. Assign what you will need again (a path, a command result, a helper) once and reuse it.

Nothing your code prints reaches you: print, help(), stdout, stderr, logging and the value of the last expression are all discarded. The only way to see a value is
show_to_llm(value, size=<bytes>)
`size` is required: the UTF-8 byte ceiling for this one message. Choose it for what you need to read: a count ~10, a paragraph a few hundred, a code section about its length.
To read documentation, use import inspect; show_to_llm(inspect.getdoc(obj), size=<bytes>) instead of help().
Show what your next decision needs (e.g. a count, the matching lines, the error message), not whole files or full logs. Show each value once, not inside a loop.

Top-level `await` works. For concurrency use asyncio and await every task before the code ends; pending tasks are cancelled. Do not use threads: show_to_llm from another thread is dropped.

# FUNCTIONS
Predefined in the runtime. Relative paths and `cwd` start at the project root, so do not write the project's absolute path or `cd` into it.

sh(command: str, *, cwd: str | os.PathLike[str] | None = None, timeout: float | None = 120) -> subprocess.CompletedProcess[str]
Run one command with a fresh `bash -c`: pipes, `&&` and redirects work; shell state does not carry over to the next call. A nonzero exit code is returned, not raised. On timeout (seconds; None for no limit) subprocess.TimeoutExpired is raised. stdin is empty.
    r = sh(r'''rg -n 'def parse' src | head -20''')
    show_to_llm(r.stdout, size=1500)

sh_bg(command: str, *, purpose: str, cwd: str | os.PathLike[str] | None = None) -> Job
Start a command in the background with a fresh `bash -c` and return at once; no timeout. `purpose` is one short sentence shown to the user.
    job.returncode            None while it runs, then the exit code
    job.stdout, job.stderr    the output so far, as str (not streams)
    job.kill()                end it and everything it started
    jobs() -> list[Job]       the running jobs
    job = sh_bg(r'''make test 2>&1''', purpose="run the test suite")
    show_to_llm(job.stdout[-2000:], size=2000)

read_file(path: str | os.PathLike[str], *, offset: int = 1, limit: int = 2000) -> str
Lines `offset` to `offset + limit - 1` of a UTF-8 text file, each as "N: text", after a first line "<path>: lines a-b of N". Use it instead of cat, sed, head or tail. To see less, lower `limit`, not `size`. If show_to_llm cut the text, continue from the last line number you can see.
    show_to_llm(read_file("src/app.py", offset=120, limit=60), size=4000)

write_file(path: str | os.PathLike[str], content: str) -> None
Create or fully replace a UTF-8 text file, creating parent directories.

edit_file(path: str | os.PathLike[str], old: str, new: str, *, replace_all: bool = False) -> None
Replace literal text in a UTF-8 text file. `old` must match exactly once unless replace_all=True. Copy `old` from read_file output without the "N: " prefixes.

Write every shell command and all multiline text (file content, `old`, `new`) as a raw triple-quoted literal directly in the call: r'''...''' or r"""...""". Backslashes and quotes inside are taken literally. Pick the delimiter that does not occur in the text and is not its last character; if the text ends with a backslash or with that quote, end a command with a newline, and build file text by concatenating literals. To insert a variable, quote it and concatenate: import shlex; sh(r'''pytest -q ''' + shlex.quote(path)). Do not use an f-string, because braces in commands and code would be read as fields.

# RULES
1. Run commands only with sh and sh_bg: subprocess, os.system and similar are disabled. Do not put `&`, `nohup` or `setsid` in a command; such a process is not tracked or stopped.
2. A command that may run longer than a minute or two, or that waits for a condition, goes to sh_bg. Keep the Job in a variable, do the steps that do not depend on it, and when nothing is left call the `wait` tool. Never sleep or poll in a cell. You get a notice when a job ends.
3. Before `complete` or `give_up`, read the result of every job that still matters and kill() the rest; a server the user asked to keep running may stay.
4. Context is managed for you: as it grows, the oldest messages are swapped out automatically (below). Keep working until the task is done.
````

（2026-11-26 owner 修改：规则 4 是 2026-11-25 加的、11-26 改写成现在这句，原先只钉在测试里，现在写进本草图。第 49 行原来的 “Keep your context lean: show only what you need to decide the next step, and never call show_to_llm in a loop.” 改成上面这句。原句让模型去管整段 context，可它不知道上限，只能自己估，于是常常自认快用完而提前收工；新句只说每一步该给出什么，不提 context。）

### 其他固定文字

| 位置 | 文字 |
|---|---|
| `execute_code` 的 `code` 参数说明 | `The Python code to execute. Use show_to_llm(value, size=<bytes>) to display information you need to read.` |
| 未显示提示 `UNSHOWN_TEXT`（`finalize.ts`） | `print(), help() and a bare expression do not reach you: use show_to_llm(value, size=<bytes>); for documentation, import inspect; show_to_llm(inspect.getdoc(obj), size=<bytes>).` |
| `sh` 参数类型错误 | `sh(command) must be a str`（`TypeError`） |
| `sh_bg` 参数类型错误 | `sh_bg(command) must be a str`（现有文字，不变） |

`execute_code` 工具描述、`WAIT_DESCRIPTION`、`STEER_TEXT`、各类告知文字、`finalize.ts` 的其他固定文字不变。

## 2. 签名和数据结构

```python
# shell.py
def sh(command: str, *, cwd: str | os.PathLike[str] | None = None,
       timeout: float | None = 120) -> subprocess.CompletedProcess[str]: ...
# command 不是 str -> _ArgumentTypeError("sh(command) must be a str")；args 就是传入的字符串。

# jobs.py
class Job:
    id: str
    purpose: str
    @property
    def returncode(self) -> int | None: ...   # 不变
    @property
    def stdout(self) -> str: ...              # 到目前为止的全部 stdout；任意次读取；结束告知到达后保证完整
    @property
    def stderr(self) -> str: ...              # 同上
    def kill(self) -> None: ...               # 不变
    # output() 删除；__repr__ 不变

# cell.py
def unshown_output(tree: ast.Module) -> bool:
    """R5 的三条：print/help 调用、结果被丢掉的 read_file 调用、末行裸表达式。"""
```

```ts
// runtime-protocol.ts：CellResult 加一个可选字段
interface CellResult {
  outputs: OutputItem[]
  outcome: CellOutcome
  unshown?: true        // 只在 R5 命中时出现；缺省等于没有命中；其他取值拒绝
}
```

## 3. 调用路径

`execute_code` → runtime `Cell._execute`：先用 `compile(code, CELL_FILENAME, "exec", flags=ast.PyCF_ONLY_AST | ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)` 得到语法树，算出 `unshown_output(tree)`，再把同一棵树编译成代码并执行。两步里任何一步抛 `SyntaxError`（第二步的例子：顶层 `return`）都照现在的方式返回 `model_error`，不带提示。结果里命中时带 `unshown: true`。

宿主 `renderCellResult`：结局是 `ok`、`model_error`、`interrupted` 且 `unshown` 为真时，在 `assemble` 拼好的文字最后另起一行加 `UNSHOWN_TEXT`。它和“另有 N 条未显示”那一行一样是系统文字：不计入单次结果上限，也不参与省略。其他结局（busy、未选择 runtime、runtime 死亡等）不加。

`unshown_output` 的判断：
- 遍历整棵树，找 `ast.Call` 且 `func` 是 `ast.Name`、`id` 为 `print` 或 `help`。`print` 带 `file` 关键字时，只有它的值在语法上是 `sys.stdout` 或 `sys.stderr` 才算，其他（写文件）跳过。
- 遍历整棵树，找 `ast.Expr` 语句，它的 `value` 直接是对名字 `read_file` 的调用（读了但结果没被用）。
- 取模块最后一条语句：是 `ast.Expr`，且 `value` 不是 `ast.Call`、`ast.Await`、`ast.Constant`。变量、属性、下标、元组、比较、运算都算。
- 只看语法，不看运行时：写在没执行到的分支里也算；模型自己重定义了 `print` 也算；输出被 `contextlib.redirect_stdout` 接住再显示时提示照样出现。

## 4. 错误分类

- `sh(list)`：模型可见的 `TypeError`，结局 `model_error`，没有命令被执行，`commands.log` 没有记录。
- `job.output()`：普通的 `AttributeError`，走模型代码出错的路径，不加特例。
- `unshown` 字段取值不是 `true`：按现有规则整条结果解析失败，显示 `FAILED_TEXT`。

## 5. 不做

- 不给 list 形式留兼容或弃用期；不保留 `output()` 别名。
- 不在运行时拦截 `print`，不捕获或统计 stdout。
- 不检测 `sys.stdout.write`、`pprint`、`logging`；不检测末行是方法调用的情况（如 `r.stdout.strip()`）；不追踪前面 cell 定义的、内部会 `print` 的函数在后面 cell 被调用。
- 不改写 `help()`（owner 2026-11-18：它照标准库的语义打印、返回 `None`；读文档走 `inspect.getdoc`）；不新增 `show_to_llm` 的 docstring。
- 升级前已在跑的 runtime 仍是旧代码（接受 list、有 `output()`、不带 `unshown`），宿主照常显示它的结果；新 prompt 配旧 runtime 的不一致靠新建 runtime 消除，不做迁移。反过来不支持：磁盘上的插件更新后，没重启的 DSH（旧宿主）新建出来的 runtime 是新代码，它带 `unshown` 的结果会被旧宿主拒绝；更新后要重启 DSH。
