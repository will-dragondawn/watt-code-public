# F6.5 草图

参照：
- Watt v2 `../watt-monorepo`：`experiments/reading_v2/`（`pipeline.py`、`schemas.py`、`views.py`、`documents.py`、`chunking.py`、`concurrency.py`、`config.py`、`request.py`、`model.py`、`model_client.py`、`tests/`、`benchmark/`）；`packages/watt-reading-agent/src/reading_agent/v2/` 是同一份代码的后续版本（`pipeline.py`、`config.py` 有改动，另有 `types.py`），以它为准；`packages/watt-engine/src/watt_engine/ptc/context_usage/history_semantic.py` 是旧的调用方（只看它怎么组请求）。
- 本仓库：`tests/support/mock_service.py`（官方 MCP SDK 的无状态 HTTP 服务、输出 schema、`serverInfo`）、`tests/support/requirements.in`、`scripts/runtime_env.py`（按锁文件建环境）、`packages/dsh-plugin/src/index.ts`（system prompt 的 `# SWAPPED-OUT CONTEXT`）、F6.1 / F6.2 / F6.3 的草图。

## 先验证（实现的第一个任务，R15）
1. 用官方 MCP SDK 起一个 handler 里 `await asyncio.sleep(60)` 的服务；用 F6.2 的 client 调它，5 秒后取消（`asyncio.wait_for`）。handler 在 3 秒内收到 `CancelledError`。不成立时（uvicorn 在断开时只往 `receive()` 送 `http.disconnect`，SDK 未必据此取消 handler）改用退路：`server.py` 在 ASGI 这一层自己等 `http.disconnect`，等到就取消这次请求的 task；退路也不成立才停下来报告。
2. DeepSeek V4.1 Flash 在原生接口上按 v2 `model.py` 的方式（strict tool schema、关掉思考）返回结构化输出，`GistOutput` 和 `ReadingDraft` 各成功一次；回应的用量里有缓存命中的 token 数。
3. 原样搬来的代码经真实的 runtime 和 `svc` 调用，对 1 MiB 和 5 MiB 上下的两个真实换出文件各问一个问题，各跑三次，记下总耗时和各阶段耗时。5 MiB 的中位数超过 30 秒时，R12 的例子改用 `svc_bg` 的写法（见下），并在报告里说明。
4. 路径原样当文档名时（带 `/`、带空格、很长），`views.py` 的渲染和出处映射都正常，基线样本的结果不变。

## 目录

```
packages/semantic-service/
  requirements.in / requirements.lock    # pydantic、openai（v2 的模型 client 用的官方 SDK）、mcp、uvicorn；与 runtime 的锁文件无关
  semantic_service/
    __main__.py      # 启动
    server.py        # MCP 这一层：一个 ask
    settings.py      # 读配置、检查权限
    usage.py         # usage.jsonl
    reading/         # 搬来的 v2：pipeline、schemas、views、documents、chunking、concurrency、types、model、model_client
  baseline/          # samples/、run.py、prices.toml、RESULTS.md、results/*.json
  tests/             # 搬来的 v2 离线测试（fake_model）加本 feature 的
```

- 搬的时候只做下面五处改动（加上「一次 ask」里写的第 6 处：按范围读），别的逐字不动，作为基线：
  1. `langchain_core.messages` 的三个类换成 `{"role", "content"}` 的 dict。
  2. `config.py` 的环境变量读取换成 `settings.py` 传进来的值；按模型名分供应商的路由（`provider_for`、`wire_model_for`、`build_route` 里的两把 key）删掉，`request_payload` 里 `strict` 和 `extra_body` 改为取配置里的两项。
  3. `request.py` 的 JSON 请求文件解析删掉，只留 `DocumentRef`、`Question`、`ReadRequest` 和入口上限。
  4. `concurrency.call_with_retry`：`acquire` 之后用 `try/finally` 保证名额归还。现在 `await call()` 被取消时 `CancelledError` 越过三个 `except`，名额不还。
  5. `model_client.StructuredModel` 的 `audit_path` 固定不用（它会把模型的原始输出写盘）。
- 环境：`python3 scripts/runtime_env.py <base python> --semantic-service` 按 `packages/semantic-service/requirements.lock` 建好并打印它的 Python（同 `--test-service` 的做法）。Python 版本同 `scripts/runtime-python-version`。

## 服务目录和配置

默认 `~/.watt-code/semantic/`，`--dir` 可改（测试和评测用）。目录不存在时启动报错并打印下面的样例，不自动创建。

```toml
# ~/.watt-code/semantic/config.toml  （里面有 key，自己 chmod 600）
base_url = "https://api.deepseek.com/beta"   # 必填
model = "deepseek-flash"                     # 必填，原样发给供应商
api_key = "sk-..."                           # 必填
context_window = 1000000                     # 必填，token
strict_tools = true                          # 可选，默认 false：tool schema 带 strict，并去掉 DeepSeek strict 不收的长度约束
extra_body = { thinking = { type = "disabled" } }   # 可选，默认空：原样并进请求体
max_input_bytes = 10485760                   # 可选，默认 10 MiB
max_concurrency = 8                          # 可选，默认 8
```

- 未知的键拒绝启动。`settings.py` 是唯一读这个文件的地方；key 只进 `model_client` 的请求头，不进日志、异常文字、`usage.jsonl`。

## 启动

```
<python> -m semantic_service [--dir DIR] [--port 8932]
# 标准输出恰好一行：
http://127.0.0.1:8932/mcp
```
`uvicorn` 绑 `127.0.0.1`，没有改成别的地址的参数。端口被占用时退出并报错，不换端口（登记的地址要稳定）。

## 契约（单向门：登记后生成的类型和 prompt 里的例子都依赖它）

```python
class Section(BaseModel):
    line_start: int = Field(ge=1, description="First line to read, 1-based.")
    line_end: int | None = Field(default=None, ge=1, description="Last line to read, inclusive. Omit to read to the end of the file.")

class File(BaseModel):
    path: str = Field(description="Absolute path of an existing UTF-8 text file. Directories are not accepted.")
    sections: list[Section] | None = Field(default=None, description="Read only these line ranges. Omit to read the whole file. A citation's line_start and line_end can be passed back here.")

class AskRequest(BaseModel):                      # ask 的输入 schema
    question: str = Field(min_length=1, description="One question in plain language. Say what you want to know, not which words to look for.")
    files: list[File] = Field(min_length=1, description="The files to read.")

class Citation(BaseModel):
    path: str = Field(description="One of the paths you passed.")
    line_start: int = Field(ge=1, description="First line, 1-based, counted in the whole file.")
    line_end: int = Field(ge=1, description="Last line, inclusive.")

class Answer(BaseModel):                          # 输出 schema，title 是 "Answer"
    status: Literal["answered", "partial", "unanswered"] = Field(description="answered: fully supported by the files. partial: usable, but see gaps. unanswered: the files do not say.")
    answer: str = Field(description="The conclusion; empty when unanswered.")
    citations: list[Citation] = Field(description="Where the answer comes from. Read those lines with read_file when you need the original wording.")
    gaps: list[str] = Field(description="What could not be determined or could not be read.")
```

- 函数名 `ask`，描述：`Read the given files and answer one question about them, with citations. Use it when you need a conclusion and the answer is spread over the text or has no keyword to search for; use rg and read_file when you need the exact text.`
- `serverInfo`：`name = "semantic"`，`title = "Semantic reading"`，版本取 package 版本，`description = "Answers questions about local text files by reading them with a language model."`
- 以后加字段只加可选的。`AskRequest`、`File`、`Section` 拒绝未知字段（`extra="forbid"`）；`Answer` 和 `Citation` 不设 forbid，这样服务加了输出字段时旧 runtime 里生成的类型仍然验得过。

## 一次 ask（`server.py`）

```python
async def ask(request: AskRequest) -> Answer:
    # 1. 检查 files（R3）：逐项 os.path.isabs；os.stat 是普通文件；os.path.realpath 不得重复；
    #    Section 的 line_end < line_start 报错。不读内容。
    # 2. 第一道上限（R4）：没给 sections 的文件 st_size 加总 > max_input_bytes 就报错；
    #    给了 sections 的文件 st_size > MAX_FILE_BYTES（256 MiB）就报错。
    # 3. 逐个读入并按 UTF-8 解码，解不了的报错（带序号）。给了 sections 的文件：用 Document 现成的行表
    #    把每个 Section 换成字节区间（line_start 超过行数报错，line_end 截到末尾），merge_spans 合并。
    #    第二道上限（R4）：全部选中的字节数 > max_input_bytes 报错；为 0 报「空」。
    # 4. 组 ReadRequest：每个文件一个 DocumentRef(name=传入的路径原文, ...)，一个 Question(kind="explain")，task_context 为空。
    #    run_read 多收一个参数：每个文档要读的字节区间（没给 sections 的是整篇）。它只在一处用：
    #    分片时对这些区间用 split_span，代替对整篇用 split_document。出处映射和行号不用改，
    #    因为它们本来就按整篇里的字节位置工作。精读前给候选范围前后各补两行上下文的那一步
    #    （document.expand）要截在选中的区间之内，否则会把范围外的行发出去。这两点合起来是对搬来的代码的第 6 处改动。
    #    run_read 还收第 3 步读到的字节（contents）：区间是在这份字节上算的，流水线就用这一份，不再从磁盘读第二次；
    #    结束时 v2 原有的检查会把磁盘上的文件和这份字节比一次，变了的文件不给出处、status 降为 partial。
    # 5. model = StructuredModel(...)   # 每次 ask 新建一个，这次的逐次用量记在它身上；底层的 AsyncOpenAI 全进程一个
    #    result = await run_read(request, settings, call_structured=model)
    # 6. R6：model 的逐次记录里没有一次收到过供应商的正常回应 → 报「供应商不可用」的错。
    #    有片没读成（skim 被放弃的片数 > 0，或有精读批被放弃）：status 是 answered 的降为 partial，
    #    是 unanswered 的也改成 partial（answer 为空）；gaps 加固定的一条（见下）。
    # 7. 把 QuestionResult 映射成 Answer：出处按 (path, 行) 去重，重叠或相邻的行范围合并，排序；
    #    v2 放进 gaps 的失败说明（带异常文字的那几种）换成固定文字，模型写的缺口原样保留。
    # 第 1 到 7 步之外的任何 Exception：对外报固定的一句，traceback 进标准错误。
    # finally：写 usage.jsonl 一行（R10）。CancelledError 时 ending 记 "disconnected"，照常往外抛。
    ...
```
- 断开（R8）：SDK 在连接断开时取消 handler 的 task（先验证第 1 项）。`run_read` 里的 `asyncio.gather` 把取消传给每个进行中的 `httpx2` 请求。名额的归还靠上面的第 4 处改动。
- 报错的固定文字（MCP 的 `isError` 结果，到模型那边是 `svc.ToolError: semantic.ask: <下面的文字>`）：

```
files[2].path is not an absolute path: notes.txt
files[0].path does not exist: /abs/missing.txt
files[1].path is not a regular file: /abs/dir
files[0].path is not valid UTF-8: /abs/image.png
files[3].path repeats files[0].path: /abs/a.txt
files[0].path cannot be read: /abs/secret.txt
files[0].sections[1] ends before it starts: 120-80
files[0].sections[0] starts at line 9000, but the file has 4210 lines: /abs/a.txt
files[0] is 300000000 bytes, over the 268435456-byte limit for a file read by sections: /abs/big.log
nothing to read: the files or the selected sections are empty
the selected text totals 12345678 bytes, over the 10485760-byte limit; pass sections to read part of a file
the model provider returned no usable response; nothing was answered
internal error in the semantic service; see its log
```
- `gaps` 里的固定文字：

```
3 of 10 parts of the files could not be read; the answer may be incomplete
a reading step failed; the answer may be incomplete
```
- `question` 为空、`files` 为空、行号小于 1 在模型那边构造 `AskRequest` 时就由 pydantic 报错（F6.1 R6），到不了服务。

## usage.jsonl（R10）

```python
{"v": 1, "at": "<ISO time>", "ending": "returned" | "error" | "disconnected",
 "status": "answered" | "partial" | "unanswered" | null,      # 只有 returned 时有值
 "files": [{"path": "/abs/...", "sections": [[4120, null]] | null}], "total_bytes": 123456,   # total_bytes 是选中的字节数 "model": "<供应商回报的模型名，没有就是配置里的>",
 "chunks": 2, "skim_calls": 2, "close_read_calls": 1, "merge_calls": 0,   # disconnected 时这四项是 null
 "attempts": 3,                                                             # 实际发出的请求数，下面的 token 是它们的合计，disconnected 时也有
 "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "wall_ms": 0}
```
`error` 包括 R3、R4 的拒绝（那时调用数和 token 都是 0）。追加写，每行一次 `write`；不轮转（一行几百字节）。

## system prompt（R12，`# SWAPPED-OUT CONTEXT` 一节末尾，接在 `rg` 的例子后面）

```
When you need a conclusion from those cycles rather than their exact text (what you already tried, why an approach was dropped, what the user asked for), ask the semantic service instead of reading the text back:
    from svc.semantic import ask, AskRequest, File, Section
    r = await ask(AskRequest(question="Which fixes did I try for test_parse_date, and why did each fail?", files=[File(path=str(SWAPPED_OUT))]))
    show_to_llm((r.status, r.answer, r.gaps, r.citations), size=3000)
Citations are line ranges in the file; read those lines with read_file when you need the original wording. When you know which cycles hold the answer, find their first line with rg -n '^===== cycle' and read only from there: File(path=str(SWAPPED_OUT), sections=[Section(line_start=4120)]). Otherwise leave sections out: text outside them is not read at all. If svc.semantic cannot be imported it is not available in this runtime: use rg and read_file.
```

先验证第 3 项里 5 MiB 的中位数超过 30 秒时，中间两行换成：

```
    call = svc_bg(ask(AskRequest(question="...", files=[File(path=str(SWAPPED_OUT))])), purpose="recall the fixes already tried", timeout=300)
then call the wait tool; after the notice, show_to_llm(call.result(), size=3000).
```

## 基线和优化（R13、R14）

```
baseline/samples/<case>/documents/*    # 文本文件
baseline/samples/<case>/questions.json # v2 benchmark/questions.json 的格式：
#   [{"question_id", "text", "expected_all": [...], "citation_contains": [...], "expect_unanswered": false,
#     "sections": {"<文档名>": [[line_start, line_end | null]]}}]   # sections 是本 feature 加的，可选
baseline/prices.toml                   # 每个模型的输入、缓存命中、输出单价（美元每百万 token），抄官方价目并写日期
<python> -m baseline.run --dir <服务目录> [--case NAME] --label <名字> --runs 3
# 直接调 reading.run_read，不经 HTTP；一个问题一次 run_read（和服务的用法一样，不照 v2 把一个 case 的问题合成一次）。写 baseline/results/<label>.json，并在 RESULTS.md 追加一行：
# label、模型、三次运行各自的通过题数/总题数、耗时中位数、输入/缓存命中/输出 token、花费、留下还是没留下及原因
```
- 一题是否通过用 v2 `benchmark.py` 的判定函数原文，不重写：要求 `status` 是 `answered`、`expected_all` 的词都在回答里、`citation_contains` 的片段按字节区间落在出处里；`expect_unanswered` 的题要求 `unanswered`。
- 样本：v2 `benchmark/` 的四题搬过来；另加真实换出文件的样本（来自本项目自己的评测运行，至少 6 题，其中至少 1 题应当答不出、至少 2 题的依据分散在三处以上、至少 2 题各有「整个文件」和「只读一段」两种问法）。样本进 git 前确认里面没有凭据。
- 依次试的四项，每项一个开关或一个配置值，一次只动一项：
  1. **单片时跳过粗读**：全部文件能放进一片时不做 skim，整篇直接精读。是 `run_read` 开头的一个分支；多片时照旧先 skim。
  2. **原文在前**：skim 和精读的 prompt 改成原文在前、问题在后，让同一个文件上的后续提问命中供应商的缓存。看 `cache_read_tokens` 和花费。
  3. **分片大小**：`CHUNK_HEADROOM` 从 0.8 往下试两三个值，看耗时和通过题数。
  4. **模型**：GPT-5 nano、Gemini Flash-Lite、Claude Haiku 5.5 各跑一遍，只换配置（地址、模型名、key、窗口、`strict_tools`、`extra_body`）。某一家用它的 OpenAI 兼容接口跑不通结构化输出时，记进表里并跳过，不为它加代码。结果记表，不改默认值。
- 留下的改动合进默认行为，试验用的开关删掉；没留下的连代码一起删。

## 明确不做
- 不做 `locate`、模式参数、`kind`、多问题、出处带原文。
- 范围只按行号给：不按 cycle 号、不按字节、不按关键词；服务不认识换出文件里的 cycle 标记。
- 服务里不设总期限，不收 timeout；不做 token 预算；不重试整个 `ask`。
- 不建索引，不缓存结果，不存会话；不认识 `SWAPPED_OUT`。
- 不绑 `127.0.0.1` 以外的地址；不做登录；不检查配置文件的权限；不拦对服务目录的读取。
- 不做全进程共用的并发闸门（触发：真实使用里几个 `ask` 同时跑把供应商打到限流）。
- 不做自动启动、健康检查、守护；runtime 和宿主不启动它。
- 不搬 `graph.py`、`notebook.py`、`budget.py`、`sources/`、迁移、Postgres、Handle、跟随指针。
- `packages/runtime`、`packages/dsh-plugin` 除 system prompt 那一段外不改；F6.1 到 F6.3 的行为不改。
