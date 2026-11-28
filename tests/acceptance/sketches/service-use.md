# F6.1 草图

参照：Watt v2 `../watt-monorepo`：`services/tool-service/src/watt_tool_service/type_system/dto_library.py`（`datamodel-code-generator` 从 JSON Schema 生成 pydantic 类型）、`stub_generator.py`（`_schema_type_to_hint`、`_render_field_line`）、`store.py`（`_render_function_method`）。本项目：`packages/runtime/watt_code_runtime/server.py`（协议 v2、`job_ended` 事件）、`cell.py`（顶层 await，每个带 await 的 cell 一个 `asyncio.run`）、`output.py`（`ModelVisibleError`）、`packages/dsh-plugin/src/runtime-registry.ts`（登记表 v2）、`runtime-manager.ts`（`startRuntime` 的 argv 和 `sandbox.confine`）、`client/index.ts`（面板和下拉框）。

## 先验证（实现的第一个任务，R14）
1. `scripts/runtime-python-version` 指定的 Python 上，pydantic、官方 MCP Python SDK（`mcp`）、`datamodel-code-generator` 能按锁文件装进一个 venv；`python -I` 启动时能 import 它们。
2. 官方 SDK 的 Streamable HTTP client 能在 `asyncio.run` 起的一次性事件循环里完成「连接 → 列函数 → 调用 → 关闭」，同一进程里连续两个 `asyncio.run` 各做一次都成功。
3. 对一个声明了输出 schema 的函数，调用结果里有结构化内容，能被生成的 response 类型验过。同时记下官方 client 在这三种情况下各抛什么：返回值缺必填字段、没有结构化结果、连接被拒（它可能自己先按服务的 schema 校验，连接错误可能包在 `ExceptionGroup` 里）；`call` 里取原文的写法按这个结果定。
4. 起进程守卫（`spawn_guard`）不拦这条调用路径。
5. 扫描进程在 `sandbox.confine` 的 `workspace-write` 下能联网、能写生成目录。
6. 已经存着 v2 登记表的 `DSH_HOME`，升级后原有的 runtime 记录和绑定都还在。存储域的版本号（`RUNTIME_DOMAIN_VERSION`）保持 2，只把登记表内容里的 `v` 升到 3；如果存储域不允许这样做，停下来报告。

## 目录和契约摘要

```python
# catalog.json，生成目录里的一份，也是 svc.help 的数据来源
{
  "v": 1,
  "service": "reader",                # 登记的名字
  "description": "...",               # 服务自己的说明文字，没有就是 ""
  "functions": [
    {
      "name": "ask",                  # Python 函数名
      "tool": "ask",                  # 服务那边的原名
      "description": "...",
      "request": "AskRequest",        # 类型名
      "response": "Answer",           # 类型名，或 null 表示返回 str
      "binding": {"kind": "mcp"}      # 怎么调用；未知的 kind 必须拒绝；不进摘要
    }
  ],
  "types": {"AskRequest": {<JSON Schema>}, "Answer": {...}, "Citation": {...}}
}
```

- 契约摘要 = 对 `{"functions": [...], "types": {...}}` 做规范化 JSON（键排序、无多余空白、UTF-8）后的 SHA-256 十六进制，其中 `functions` 先按 `name` 排序、每项去掉 `binding`。`description`（服务级）和服务自报的版本不进摘要；函数和字段的描述进摘要。
- 「函数列表 → 目录 → 摘要」整个过程只有一份实现（`contract.py`，纯标准库），扫描进程和 runtime 都用它；目录里只有从服务的 schema 直接得到的东西，没有生成器起的名字。
- `types` 里有两种：每个函数的 request 和 response（名字按 R3），以及各函数 schema 里 `$defs` 的每一项（名字用 `$defs` 的键，各函数的 `$defs` 合并，同名同内容算一个，同名不同内容失败）。内联的匿名对象留在所属类型的 schema 里，不单独成项；生成器给它起的类名只在生成的代码里，`svc.help` 把它显示成 `dict`。

## 扫描（宿主起的一次性进程）

```
<python> -I <runtime 包>/service_scan.py --name reader --url http://127.0.0.1:8931/mcp --out <DSH_HOME>/watt-code/services
```
标准输出恰好一行 JSON：

```python
{"ok": true, "digest": "<64 hex>", "functions": 2, "title": "Reader", "version": "0.3.1"}   # title/version 没有就是 null
{"ok": false, "error": "<一句话原因>"}
```

- 生成位置 `<out>/<name>/<digest>-g<N>/`：`N` 是 `service_scan.py` 里的生成器版本常数，生成的代码形状或 `call` 的签名一变就加一，这样旧目录不会被新代码复用。里面是 `<name>/__init__.py` 和 `catalog.json`。先写进同级的临时目录，在扫描进程里 import 一次生成的包，成功后再改名；import 失败算扫描失败。目标已存在就不生成，直接报告成功。
- 进程由宿主用 `sandbox.confine(argv, { mode: 'workspace-write', workspaceRoot: <out>, additionalWritableRoots: [] })` 约束，环境变量用 `scrubbedParentEnv()`。60 秒没结束就杀掉，算扫描失败。

生成的 `<name>/__init__.py`：

```python
"""<服务说明>"""
from pydantic import BaseModel, Field          # datamodel-code-generator 的输出
from service_client import call as _call

class Citation(BaseModel): ...
class AskRequest(BaseModel): ...
class Answer(BaseModel): ...

async def ask(request: AskRequest) -> Answer:
    """<函数描述>"""
    return await _call("reader", "ask", AskRequest, request, Answer)

async def raw(request: RawRequest) -> str:      # 服务没给输出 schema
    """..."""
    return await _call("reader", "raw", RawRequest, request, None)

__all__ = ["ask", "raw", "AskRequest", "Answer", "Citation", "RawRequest"]
```

## runtime 这边（Python）

启动参数加 `--services <DSH_HOME>/watt-code/services/manifests/<runtimeId>.json`，宿主在启动前写好：

```python
{"v": 1, "services": [{"name": "reader", "url": "http://...", "digest": "<64 hex>", "path": "<out>/reader/<digest>-g<N>"}]}
```

```python
# service_client.py
class ToolError(ModelVisibleError): ...

async def call(service: str, tool: str, request_type: type[BaseModel], request: object,
               response_type: type[BaseModel] | None):
    # 0. request 不是 request_type 的实例：抛模型可见的 TypeError，文字见下；不发请求。
    # 1. arguments = request.model_dump(mode="json", by_alias=True, exclude_unset=True)
    # 2. 用官方 client 连接清单里的 url，调用 tool，关闭连接。（F6.2 已替换，见 [service-use-improvement](../service-use-improvement/spec.md)：改用 `mcp_http.call_tool`）
    # 3. response_type 不是 None：把结构化结果验成 response_type 并返回。
    #    response_type 是 None：把文本内容块用 "\n" 连起来返回。
    # 4. 第 2、3 步里的 Exception 都变成 ToolError（文字见下）；抛出前调用 contract_changed(service)。
    #    asyncio.CancelledError 和 KeyboardInterrupt 原样放过，不比较。
    ...

async def contract_changed(service: str) -> bool:
    # 读一次函数列表，整理成目录，算摘要，和清单里的 digest 比。
    # 这一步自己出任何错都返回 False。返回 True 时调用 on_stale(service)，同一个服务只通知一次。（F6.2 已替换，见 [service-use-improvement](../service-use-improvement/spec.md)：每次都通知）
    ...

def bind_svc(manifest_path: str, on_stale: Callable[[str], None]) -> types.ModuleType:
    # 建一个名为 svc 的 module，__path__ 是清单里每个服务的 path；
    # 逐个 import svc.<name>，失败的记进 journal 并跳过；
    # 挂上 svc.help 和 svc.ToolError；放进 sys.modules 和 Cell 的 namespace。
    ...

def help(name: str | None = None, *, detail: bool = False) -> str: ...   # 挂成 svc.help
```

固定文字：

```
svc.ToolError: reader.ask: <detail>
TypeError: reader.ask() takes an AskRequest, not dict
```
`<detail>` 的来源：服务返回错误时是它的文本内容；client 抛异常时是异常的文字，`ExceptionGroup` 取出里面各个异常的文字用 `; ` 连起来；返回值验不过时是 pydantic 的 `errors(include_input=False)` 逐条写成 `<字段路径>: <msg>`，不带返回值本身。

契约变了时，在 `ToolError` 的文字后面另起一行：

```
The contract of service "reader" has changed since this runtime was created; its functions and types here are out of date. Tell the user to switch this session to a new runtime.
```

`svc.help` 的输出。每一层两个模式：默认是短的，`detail=True` 是长的（owner 2026-11-19 改定，原来是 `deps=True` 只管后两层）：

```
svc.help()
# namespaces
reader
No services are registered.                      # 一个都没有时，只有这一行

svc.help(detail=True)
# namespaces
reader
    <服务说明全文，每行缩进四格；没有说明就只有名字>

svc.help("reader")
# svc.reader
ask
raw

svc.help("reader", detail=True)
# svc.reader
async def ask(request: AskRequest) -> Answer:
    """<函数描述全文>"""

async def raw(request: RawRequest) -> str: ...   # 没有描述的函数

svc.help("reader.ask")
# from svc.reader import ask, AskRequest, Answer
async def ask(request: AskRequest) -> Answer:
    """<函数描述全文>"""

class AskRequest(BaseModel):
    question: str = Field(description="...")
    scope: Scope | None = Field(description="...")

class Answer(BaseModel):
    text: str
    citations: list[Citation]

svc.help("reader.ask", detail=True)              # 上面的内容，后面跟嵌套类型，按离得近的先打，每个只打一次
class Scope(BaseModel): ...
class Citation(BaseModel): ...

svc.help("reader.Answer")                        # 类型本身
svc.help("reader.Answer", detail=True)           # 后面跟嵌套类型
svc.help("nope")
# "nope" is not a namespace, function or type. svc.help() lists the namespaces.
```
字段行的写法照抄 Watt 的 `_render_field_line`（类型、`| None`、`Field(description=..., 约束)`、`Literal[...]`）。

## 控制协议 v3
- `PROTOCOL_VERSION = 3`。新增事件，发给所有握过手的连接，丢了不补（下次扫描会发现）：

```python
{"type": "service_stale", "service": "reader"}
```
- 请求种类不变。

## 宿主这边（TypeScript）

```ts
// runtime-protocol.ts，登记表 v3
export interface ServiceRecord {
  v: 1
  name: string                       // R1 的规则；也是 namespace
  url: string
  addedAt: string
  scan: null | { at: string, ok: true, digest: string, functions: number, title: string | null, version: string | null }
             | { at: string, ok: false, error: string, digest: string | null }   // digest：上一次成功的摘要（F6.2 已替换，见 [service-use-improvement](../service-use-improvement/spec.md)：这次看到的摘要）
}
export interface RuntimeRecord { v: 3, /* 原有字段 */ services: Record<string, { url: string, digest: string }> }   // 创建时注入的
export interface Registry { v: 3, runtimes: ..., bindings: ..., services: Record<string, ServiceRecord> }

// 过期是算出来的，不存
export function staleServices(runtime: RuntimeRecord, services: Record<string, ServiceRecord>): string[]
// 只对 state 不是 'dead' 的 runtime 算，dead 返回 []。
// 返回名字：runtime 有而登记里没有的；登记里的 url 或最新成功摘要和 runtime 记的不同的；登记里扫描成功而 runtime 没有的。
```

- 内容为 v2 的登记表读入时补上 `services: {}`，每个 runtime 记录补 `services: {}`，下一次写入时存成 v3；其它版本照旧拒绝。存储域版本不动（先验证第 6 项）。
- Remote 上新增四个操作：`listServices`、`addService(name, url)`、`removeService(name)`、`scanServices()`。`addService` 做 R1 的校验后立即扫描一次。
- `startRuntime`：先 `scanServices()`，把扫描成功的写进清单文件和 `RuntimeRecord.services`，再启动。
- 收到 `service_stale`：重新扫描那一个服务。
- 登记表里服务或 runtime 的摘要有变化时，发一次现有的 `SelectionChanged`，客户端刷新。

## UI
- 面板顶部两个 tab：「Runtime」（现有内容）和「服务」（R10）。打开「服务」tab 时调用一次 `scanServices()`。
- 过期标记：面板里 runtime 那一行、`conversation.input.left` 的下拉框旁各一个橙色标签，文字：`服务已变，新建 runtime 后生效：reader, serena`。输入区不随消息滚动，所以标签一直看得见。

## system prompt 新增的固定一段

一直存在，不随有没有登记服务而变。例子用占位符；有了真实的服务（阅读服务）后换成它，那是 F6.5 的改动。

```
svc
Services registered by the user are Python packages under svc, one namespace per service. Every function is async and takes one request object:
    from svc.<namespace> import <function>, <Request>
    result = await <function>(<Request>(...))
svc.help returns text; pass it to show_to_llm. What each form shows:
    svc.help()                                       the namespace names, one per line
    svc.help("<namespace>")                          its function names, one per line
    svc.help("<namespace>.<function>", detail=True)  the function's stub, its request and response types, and the types nested in them
    svc.help("<namespace>.<Type>", detail=True)      the stub of one type and the types nested in it
With detail=True the first shows what each service is for and the second every function's stub; without it the last two leave the nested types out.
A failed call raises svc.ToolError. Use asyncio.gather to run calls in parallel and asyncio.wait_for to bound one.
```

## 环境
- `packages/runtime/requirements.lock`：三个包及其依赖，固定版本和哈希。
- `scripts/deploy.sh`：在现有的 runtime Python 上用 uv 建 venv（`$HOME/.cache/watt-code/runtime-env/<锁文件哈希>`），按锁文件安装，`config.python` 写成 venv 里的 Python。

## 测试用的服务
`tests/support/mock_service.py`：用官方 SDK 起一个 HTTP 服务，四个函数：两个带嵌套类型、返回同一个输出类型，一个没有输出 schema，一个固定返回错误。启动参数 `--contract 2` 给第一个函数的 request 加一个必填字段：旧 runtime 按旧 request 调用会被服务拒绝，用来制造不兼容的契约变化。`--bad-result` 让第一个函数的返回值缺一个必填字段。（F6.2 已替换，见 [service-use-improvement](../service-use-improvement/spec.md)：多了 `needs_input`、`--sse` / `--json` / `--page-size`，跑在测试自己的环境里）

## 明确不做
- 不做 `svc.search`，不做任何排序模型。
- 不解析服务声明的异常；不做修补层；不改服务的输出大小。
- runtime 不起、不停任何服务进程；不保留跨 cell 的连接；不重试。
- 不在跑着的 runtime 里替换 module；不自动新建或停掉 runtime。
- 清单和生成目录里不出现凭据字段；runtime 的环境变量不变。
