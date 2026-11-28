# F6.3 草图

参照：`packages/runtime/watt_code_runtime/jobs.py`（`Job`、`_running`、`kill_job`、`running_jobs`、`bind_sh_bg` 的参数检查和 `on_ended`）、`server.py`（`_job_summary`、`status.jobs`、`_job_ended`、`kill_job` 请求）、`cell.py`（`_deliver`：非主线程的 `show_to_llm` 被丢弃）、`packages/dsh-plugin/src/job-notice.ts`（告知按任务 id 和原因生成，不用改）、`runtime-protocol.ts`（`JobSummary`）、`index.ts`（`wait`、system prompt）、`client/index.ts`（任务行）。标准库：`asyncio.run_coroutine_threadsafe`、`concurrent.futures.Future`。

## 先验证（实现的第一个任务，R12）
1. 在一个后台线程里 `loop.run_forever()`，从主线程把一次 F6.2 client 的服务调用交给它，结果是类型实例；主线程同时用 `asyncio.run` 跑另一个调用，互不影响。
2. 下面写的提交方式得到的 Future，在这些情况下的表现与 `asyncio.run_coroutine_threadsafe` 返回的相同：正常返回、抛异常（`result()` 抛同一个异常对象）、运行中 `cancel()`、提交后立刻 `cancel()`（task 还没开始）、协程自己以 `CancelledError` 结束。每种情况记账恰好发生一次，且发生在 task 结束之后。
3. 调用进行到一半时 `cancel()`：协程在等网络的地方收到取消并结束，不冒出别的异常，后台循环继续可用。记下从 `cancel()` 到 task 真正结束用了多久。
4. 协程里调用 `sys.exit()` 之后，后台循环还在跑，别的后台调用正常结束，新的 `svc_bg` 可用。
5. `svc.ToolError` 在 cell 里从 `result()` 冒出来时，模型看到的文字和直接 `await` 时相同。
6. 起进程守卫（`spawn_guard`）不拦后台线程上的调用路径。
7. 后台循环上用 `asyncio.timeout` 包住协程：到时 `result()` 抛 `TimeoutError`，`scope.expired()` 为真；协程里模型自己写的 `asyncio.wait_for` 先超时的时候，`scope.expired()` 为假。

## command center（Python）

```python
# background_calls.py
def bind_svc_bg(defer_interrupts: Callable[[], ContextManager[None]],
                commands_log, runtime_dir: str,
                on_ended: Callable[[str, str], None],
                current_execution: Callable[[], str | None]) -> Callable[..., concurrent.futures.Future]:
    # on_ended(job_id, cause)：与 bind_sh_bg 的相同，cause 是 "finished" 或 "stopped"。
    ...

# 绑进 Cell 的 namespace：
def svc_bg(coro, *, purpose: str, timeout: float | None = None) -> concurrent.futures.Future: ...
# jobs.py 里的 sh_bg 同样加一个参数：
def sh_bg(command: str, *, purpose: str, cwd=None, timeout: float | None = None) -> Job: ...
# 返回的 Future 上另有：.id（"jb1_<uuid4>"）、.purpose

def kill_call(job_id: str) -> bool: ...      # 宿主的停止；不在跑时返回 False
def running_calls() -> list: ...             # 在跑的登记，供 status 和 jobs() 用
```

- 后台循环和它的线程在第一次 `svc_bg` 时创建，daemon，之后一直在。线程的入口在 `run_forever()` 因为某个协程抛出 `SystemExit` 或 `KeyboardInterrupt` 而返回时重新进入它：一个协程不能把循环带走。
- `svc_bg`：先查参数（`inspect.iscoroutine(coro)`；`purpose` 的检查和报错写法照抄 `sh_bg`）；是协程但 `purpose` 不对时先 `coro.close()` 再报错。然后在 `defer_interrupts()` 里一次做完：建 `concurrent.futures.Future`，把 `id`、`purpose` 挂上去；建登记（id、名字 = `coro.__qualname__`、purpose、开始序号和时间、执行 ID、这个 Future、`stopper = None`、`task = None`）并放进在跑的表；写 `commands.log` 的开始行；用 `loop.call_soon_threadsafe` 安排 `_start(登记, coro)`。
- `_start`（后台线程）：有时限时 task 跑的是 `_limited(登记, coro)`：`async with asyncio.timeout(剩余秒数) as 登记.scope: return await coro`（剩余秒数 = 时限减去从提交到现在已经过去的时间）；没有时限时直接跑 `coro`。`登记.task = loop.create_task(...)`，给 task 加 done 回调 `_settle`；task 还没开始就被取消时 `_settle` 里把 `coro` 关掉。如果这时 Future 已经被取消或 `stopper` 已经是 `"host"`，立刻 `task.cancel()`。
- Future 和 task 的连接照 `run_coroutine_threadsafe` 的行为写（十几行，不调用标准库的私有函数）：Future 被取消时在后台循环上取消 task；task 结束时，Future 还没被取消就把返回值或异常放进去，task 是被取消的就取消 Future。
- `_settle`（后台线程，task 结束时恰好一次）：记下 task 实际怎么结束的（返回 / 抛异常 / 被取消）；取消这次调用建出来、还没结束的 task（用一个 ContextVar 记 task 属于哪次调用；和前台 cell 结束时 `asyncio.run` 的做法一样，`gather` 里一个失败后其余的不会留在后台没人管）；从在跑的表里移除；写 `commands.log` 和 `jobs.jsonl` 的结束记录；按下表决定告知。

| task 实际怎么结束 | 谁要求过停 | 日志里的词 | `on_ended` |
|---|---|---|---|
| 任意 | 模型（Future 在 task 结束前已被取消，且宿主没有先停它） | `cancelled` | 不调用 |
| 被取消 | 宿主（`stopper == "host"`） | `stopped` | `(id, "stopped")` |
| 抛 `TimeoutError` 且 `登记.scope.expired()` 为真 | 时限 | `timeout` | `(id, "timeout")` |
| 被取消 | 没有人（协程自己以取消结束） | `cancelled` | `(id, "finished")` |
| 返回 | 没有人，或宿主（协程吞掉了取消） | `returned` | `(id, "finished")` |
| 抛异常 | 没有人，或宿主 | `raised <异常类型名>` | `(id, "finished")` |

- `sh_bg` 的时限：启动时起一个 daemon 的 `threading.Timer(timeout, job._end, ("timeout",))`，任务结束时取消它。`_stopper` 仍是先到先得；`_wait` 里 `"timeout"` 对应 `jobs.jsonl` 的 `ending: "timeout"`、`commands.log` 的 `end timeout`、`on_ended(id, "timeout")`。
- `timeout` 的检查两个函数相同：`None`，或者不是 `bool` 的 `int` / `float` 且大于 0。
- `kill_call`：Future 已经被模型取消时什么都不做，返回 False（先提出停止的算数：不改成宿主停止，不再取消一次正在收尾的协程）；否则把 `stopper` 设成 `"host"`，再用 `loop.call_soon_threadsafe` 取消 task（task 还没建时由 `_start` 取消）。
- runtime 停止时不逐个取消：进程退出，线程随之结束，不发告知（同 F2.5 的 runtime 停止）。
- `jobs()` 改为返回在跑的 `Job` 和在跑的后台调用的 Future，按开始的先后排（两种任务共用一个递增的开始序号，不靠秒级的时间戳）；它的 docstring 相应改。
- 参数错误的固定文字：

```
svc_bg(coro) must be a coroutine: call the async function without await, e.g. svc_bg(ask(request), purpose="...")
svc_bg(purpose=...) must be a str: one short sentence
svc_bg(purpose=...) must not be empty: one short sentence
svc_bg(timeout=...) must be a positive number of seconds, or None
sh_bg(timeout=...) must be a positive number of seconds, or None
```

## 直接调用的上限（改 F6.2 的 `service_client.call`）

```python
DIRECT_CALL_LIMIT_SECONDS = 60

async def call(service, tool, request_type, request, response_type):
    # 参数检查之后的全部步骤放进 asyncio.timeout(DIRECT_CALL_LIMIT_SECONDS)，
    # 除非这次调用是在后台循环上运行的（svc_bg 提交的协程里的调用）。
    # 到时：这次调用被取消，抛下面固定文字的 ToolError；不做契约摘要比较。
    # 服务在时限内返回了错误：照常抛它的错误；之后的契约摘要比较只用剩下的时间，来不及就不加「契约已变」那句。
    ...
```
- 「是不是在后台循环上」用一个 `contextvars.ContextVar` 判断：`_start` 在创建 task 之前把它设为真，task 和它里面再建的 task 都继承这个值。
- 模型自己的 `asyncio.wait_for(ask(req), 5)` 先到时，冒出去的是 `TimeoutError`，不经过这里。
- 固定文字：

```
svc.ToolError: reader.ask: no result within 60 seconds. The call was cancelled; whether the service finished it is unknown. Run a call this slow with svc_bg(...) and then the wait tool.
```

## commands.log 和 jobs.jsonl

```
<ISO time> <jb1_…> <ex1_…> start purpose=<purpose> svc_bg <name>
<ISO time> <jb1_…> <ex1_…> end returned|raised <ExceptionType>|cancelled|stopped|timeout <seconds>s
```

```python
# jobs.jsonl，后台调用的两条记录（命令任务的记录不变，没有 kind）
{"event": "start", "kind": "call", "id": "jb1_…", "args": "<协程的名字>", "purpose": "…", "executionId": "ex1_…" | null, "startedAt": "…"}
{"event": "end", "id": "jb1_…", "ending": "returned" | "raised" | "cancelled" | "stopped" | "timeout", "endedAt": "…"}
# 命令任务的 ending 也多一个取值："exit" | "killed" | "stopped" | "timeout"
```

## 控制协议 v+1
- `PROTOCOL_VERSION` 加一。`status.jobs` 的每一项多一个 `kind`：

```python
{"id": "jb1_…", "kind": "command", "args": "<命令>", "purpose": "…", "startedAt": "…", "stdoutPath": "…", "stderrPath": "…"}
{"id": "jb1_…", "kind": "call",    "args": "<协程的名字>", "purpose": "…", "startedAt": "…", "cancelling": false}
# cancelling：模型已经 cancel()、task 还没结束
```
- `job_ended` 事件和 `status.ended` 里的 `cause` 多一个取值 `"timeout"`。
- 未知的 `kind` 或 `cause` 宿主必须拒绝。`kill_job` 请求不变：runtime 先在命令任务里找，再在后台调用里找。`job_ended` 事件、`status.ended`、`ack_job_notices` 不变。

## 宿主（TypeScript）
- `JobSummary` 变成按 `kind` 区分的两种形状。`wait` 的放行：`runningJobs` 里除去 `kind` 是 `call` 且 `cancelling` 为真的，剩下不为空才放行。
- 任务历史的 `JobRecord` 同样按 `kind` 分两种：没有 `kind` 的记录是命令任务（现有形状不变）；`kind: "call"` 的是 `{kind, id, args, purpose, executionId, startedAt, endedAt, ending}`，`ending` 是 `null` 或上面五个词之一。未知的 `kind` 或 `ending` 拒绝。
- `job-notice.ts`：`JobEndCause` 加 `'timeout'`，`jobNoticeText` 多一句 `后台任务 ${jobId} 已超时，已被停止。`；`JobNotice` 的 `v` 仍是 1。
- 面板任务行：`kind` 是 `call` 时显示 purpose、`args`（协程的名字）、时长、停止按钮，不显示路径；`cancelling` 为真时停止按钮换成「正在取消」的文字（界面上是英文 `Cancelling`）；模型取消的调用结束时没有事件，面板显示着这样一行时自己每秒重新取一次列表，不经过宿主的全局变化事件。任务历史里显示 purpose、名字、起止时间和 `ending`。

## 固定文字

`WAIT_DESCRIPTION`：

```
End this turn while background jobs started with sh_bg() or svc_bg() are still running; you will be woken with a notice when one ends. Rejected when no background job is running. Use it only when nothing else in the task can proceed without those jobs.
```

system prompt，「Top-level await」那一段改为：

```
Top-level `await` works. For concurrency use asyncio and await every task before the code ends; pending tasks are cancelled. To let a service call keep running after the cell ends, hand it to svc_bg. Do not use threads: show_to_llm from another thread is dropped.
```

FUNCTIONS 里 `svc` 那一段后面加：

```
svc_bg(coro, *, purpose: str, timeout: float | None = None) -> concurrent.futures.Future
Run a coroutine in the background and return at once; it keeps running after the cell and the turn end, and you get a notice when it ends. Pass the call without `await`. `purpose` is one short sentence shown to the user. With `timeout` (seconds) a call still running then is cancelled: the notice says it timed out and result() raises TimeoutError.
    call.done()               False until it ends or you cancel it
    call.result()             the return value, or raises what the coroutine raised; it blocks until the call ends, so read it after the notice
    call.cancel()             stop it; result() then raises concurrent.futures.CancelledError
    call.id                   the id the notice carries
    call = svc_bg(ask(AskRequest(question="...")), purpose="look up the earlier decision")
For several calls, write one `async def` that gathers them and pass it to svc_bg. Do not `await` the returned object or wrap it with asyncio.wrap_future. show_to_llm inside the coroutine is dropped.
```

RULES 第 2、3 条改为：

```
2. A command that may run longer than a minute or two, or that waits for a condition, goes to sh_bg. An awaited service call is cancelled after 60 seconds; one that may take longer, or whose result you do not need for your next step, goes to svc_bg. Keep the Job or the call in a variable, do the steps that do not depend on it, and when nothing is left call the `wait` tool. Never sleep or poll in a cell. You get a notice when a job ends.
3. Before `complete` or `give_up`, read the result of every job and call that still matters and kill() or cancel() the rest; a server the user asked to keep running may stay.
```

`sh_bg` 那一段的签名和第一句改为（其余各行不变）：

```
sh_bg(command: str, *, purpose: str, cwd: str | os.PathLike[str] | None = None, timeout: float | None = None) -> Job
Start a command in the background with a fresh `bash -c` and return at once. `purpose` is one short sentence shown to the user. Without `timeout` it runs until it ends; with `timeout` (seconds) a job still running then is killed: the notice says it timed out and job.stdout holds only what was written before; job.returncode is negative unless the command caught SIGTERM and exited on its own.
```
`SH_BG_DOC`（`inspect.getdoc(sh_bg)`）同样补上 `timeout` 的这句话。

同一段里 `jobs()` 的一行改为：

```
    jobs() -> list            the running jobs: Job objects from sh_bg and call objects from svc_bg
```

## 明确不做
- 不起进程；不落盘结果；不给后台调用设超时；不在跑着的协程外面加锁。
- 不新增工具、不新增面板；告知只多「超时」这一句。
- `Job` 不加「是否超时」的属性；不给 `sh` 以外的函数设默认时限。
- 生成的函数不加 `timeout` 参数；超限不自动转后台。
- 不改 `Future` 的任何行为；不包一层自己的句柄类；不调用标准库的私有函数。
