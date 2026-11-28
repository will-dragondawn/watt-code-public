# 服务调用经宿主中转 草图

参照：`deferred-designs` #23；本项目 `runtime-manager.ts`（`FIXED_SOCKET_ROOT`、`validateSocketRoot`、runtime 启动的 `sandbox.confine` 与清单写入、`scanService`）、`runtime-protocol.ts`（`ServiceRecord`、`RUNTIME_PROTOCOL_VERSION = 4`、`execute` 帧）、`runtime/watt_code_runtime/mcp_http.py`（`_request`）、`service_client.py`（清单绑定）、`server.py`（`SWAPPED_OUT` 的设法）；DSH `packages/credentials/credentials`（`dsh-credentials`）。

## 先验证（第一个任务）
1. runtime 在它的写权限规则下能连接宿主在 `/opt/wc/` 下监听的 unix socket；扫描进程（`additionalWritableRoots: []`）同样。谁不成立，谁用 spec「假设」里的 TCP 退路，报告后继续；不放宽扫描进程的写权限。
2. 插件能把一个值写进 DSH 凭据存储并在宿主进程里读回；写入和读取的接口名、键名或记录的形态按实际定；值不出现在任何配置文件和日志里。不成立就停下来报告。
3. httpx2 的 `AsyncClient` 经 unix socket 发 POST、读事件流、`asyncio.wait_for` 取消时断开连接都正常。
4. lean-task（MCP SDK 1.32，无状态 + JSON 回应）能被现有 client 的 2026-07-28 请求读出函数列表并调用一次；不成立只记录差异，不在本 feature 里修 lean-task。

结果（2026-11-20）：1 成立，runtime、它的 `sh` 和扫描进程都能连（DSH 的 Seatbelt 规则只禁写，`connect` 不算写），不用 TCP 退路；2 成立，键名形态按 DSH 的规则改成下面「凭据」一条（owner 同意）；3 成立；4 认证通过，但 lean-task 以 HTTP 400 拒绝协议版本 2026-07-28，只记录，由另一个 feature 升 lean-task。

## 登记表（v3 → v4）

```ts
export interface ServiceRecord {
  v: 2                                     // was 1; unknown values are refused
  name: string
  registrationId: string                   // sr1_<uuidv4>, new on every add
  url: string                              // the real service address, used only by the relay
  headers: Array<{ name: string }>         // header names only, as entered; the values live in one dsh-credentials record per registration
  addedAt: string
  scan: ...                                // unchanged
}
// registry: { v: 4, runtimes, bindings, services }; v3 is read as records with headers: [] and a fresh registrationId
```
- 凭据：每次登记一条 record（`ctx.credentials`，插件 `inject` 加 `'credentials'`）。DSH 的 record key 是 `<scope>/<id>`，两段都只能是 `[a-z][a-z0-9-]*`，所以 key = `watt-code/<registrationId 里的 _ 换成 ->`（如 `watt-code/sr1-<uuidv4>`）。值：

  ```ts
  { kind: 'grant', payload: { v: 1, headers: Record<string, string> } }   // key = header name lowercased; unknown v is treated as missing
  ```
  写 `modifyRecord(key, () => record)`，读 `readRecord(key)`，删 `deleteRecord(key)`。没有请求头的服务不写 record。
- 「某个头的凭据缺失」= record 读不到，或 payload 里没有这个头（按登记表 `headers` 的顺序，报第一个缺的）。面板的 set/missing 在宿主里同样算出，只回传头名和状态。
- 添加的顺序：校验（R2，含大小写不敏感去重）→ 生成 `registrationId` → 写凭据 record → 改登记表（重名在这里拒绝）→ 失败则删掉刚写的 record → 扫描。删除：改登记表 → 删这条登记自己的 record；删 record 失败时服务照样已删除，但删除操作报错，写明哪条 record 留在凭据存储里（不自动重试）。

## 代理

- socket：`/opt/wc/relay-<DSH_HOME 的 SHA-256 前 12 位>.sock`。启动时路径已存在就删掉重建（R6）。
- 路径：runtime 的请求 `POST /<runtimeId>/<服务名>/<registrationId>`，扫描进程的请求 `POST /<服务名>/<registrationId>`（没有 runtime）；其余方法和路径 → HTTP 405 / 404（只有 client 写错才会出现）。
- 上游请求：`fetch(record.url, { method: 'POST', body: <原样流>, duplex: 'half', headers, signal, dispatcher })`，`dispatcher = new undici.Agent({ headersTimeout: 0, bodyTimeout: 0, maxHeaderSize: 1 MB })`。（实现说明：插件没有自己的 npm 依赖，取不到 undici，Node 自带的 `fetch` 又有 300 秒的头和体超时；实现用 `node:http(s)` 的 `request(url, { agent: false, maxHeaderSize: 1 MB })`，不设超时，按 `Content-Encoding`（gzip / deflate / br）用 zlib 解压，行为与这一行相同。上游连接自己的 `Host`（服务的地址）和分帧头（`Connection`、`Transfer-Encoding`）由 HTTP 库按协议生成，不是从 client 转来的。）
- 服务器：`createServer({ requestTimeout: 0, headersTimeout: 0 })`，`server.timeout` 保持 0，请求头上限保持 Node 默认；`unref()`，不单独撑住宿主进程。`headers` = client 请求里的 `Accept`、`Content-Type`、`MCP-Protocol-Version`、`Mcp-Method`、`Mcp-Name`，再 `set` 登记的头（覆盖同名），最后 `set` 会话头（R10）。不带 `Host`、`Content-Length`。
- 会话头：`X-Watt-Session-Id` = 登记表 `bindings` 里 `runtimeId` 等于路径中 runtime id 的那个会话的 `sessionId`。没有这样的绑定、是扫描进程的路径、或这个会话 id 不是合法的请求头值（R2 的 field-value 规则）时不加。client 带的同名头不在转发白名单里，从不转发。
- 回传：上游状态码、`content-type` 和回应体（解压后）流回，不带其他回应头。`Content-Encoding` 按逗号拆开、逆序逐层解码；有不认识的编码时回应体原样透传（同 fetch）。解码表是 `Map`，回调里的异常只毁掉这一个请求。client 连接关闭 → `abort()` 上游；读凭据期间 client 已走的，不建上游连接。
- 请求体等上游连接建好才开始流：连不上时请求体还没被读走，代理读完它取出 id 回错误。代理自己的拒绝同样读完整个请求体取 id（这些请求不转发）。
- 启动：宿主启动时试一次；没起来（例如 `/opt/wc` 还没建）就在每次扫描和新建 runtime 前再试，失败的原因带着 owner 的修复命令进扫描结果或新建 runtime 的报错。
- 代理自己生成的回应只有下面四种，都是 HTTP 200 + JSON-RPC 错误（`{"jsonrpc":"2.0","id":<请求体里的 id>,"error":{"code":-32000,"message":...}}`），现有 client 把 `message` 当原文放进 `svc.ToolError`。只有这四种情况下代理才读请求体（为了取 id）；正常转发时不读、不解析。文字固定，不拼接任何异常文本和头的值：

| 情况 | message |
|---|---|
| 没有这个服务名 | `service "<name>" is not registered` |
| 名字在，`registrationId` 不同 | `service "<name>" was registered again; create a new runtime to use it` |
| 某个凭据读不到 | `missing credential for header <头名>` |
| 上游连不上（fetch 在收到状态行前失败） | `cannot reach the service` |

## 清单与 client

runtime 清单（`manifests/<runtime-id>.json`）每项：

```json
{"v": 2, "runtimeId": "rt1_...", "services": [{"name": "leantask", "registrationId": "sr1_...", "relay": "/opt/wc/relay-0a1b2c3d4e5f.sock", "digest": "...", "path": "..."}]}
```
清单 `v` 1 → 2，runtime 拒绝不认识的值。`url` 不再进清单（它对 runtime 没用）。`mcp_http._request(address, ...)`：`address = (socket_path, runtime_id, service_name, registration_id)`（扫描进程的 `runtime_id` 是 `None`），用 `httpx2.AsyncHTTPTransport(uds=socket_path)`，请求 `http://relay/<runtime_id>/<service_name>/<registration_id>`（扫描进程：`http://relay/<service_name>/<registration_id>`）。扫描进程的 `--url` 换成 `--relay <socket> --name <name> --registration <id>`（TCP 退路时换成退路的 URL）。协议代码（`_meta`、头、事件流解析）不变。

## 控制协议

```ts
export const RUNTIME_PROTOCOL_VERSION = 5
| { type: 'execute', executionId: ExecutionId, code: string, showMaxBytes: number, sessionId: string }
```
runtime：

```python
# first execute: namespace["SESSION_ID"] = frame["sessionId"]
# later executes: equal -> nothing; different -> refuse the execution with a host-bug error (not model-visible text beyond the existing fixed template)
```

## system prompt（FUNCTIONS 段末尾加一行）

```
SESSION_ID: str — the id of this conversation. Pass it to a service function that asks for a session id.
```

## 面板

「Services」tab 的添加表单：Name、URL 下面一个「Headers」区：每行 Name、Value（`type=password`）、删除；「Add header」。提交时整体校验（R2），失败按行显示原因。列表每个服务多一行小字：`Authorization: set`（或 `missing`）。没有编辑。

## 不变量 2 的拒绝测试（AC-2）
登记一个测试服务，头 `Authorization: Bearer SENTINEL-<random>`。新建 runtime、扫描、调用一次成功、调用一次失败。断言哨兵不出现在：runtime 进程环境、argv、清单文件、生成目录、控制协议帧（宿主侧记录）、`commands.log`、`svc.ToolError` 文字、面板接口回应；测试服务收到的请求头里有它。

## 明确不做
grant、刷新、过期；请求头的编辑；按 runtime 选服务；代理日志；为 lean-task 改 SDK 或协议。
