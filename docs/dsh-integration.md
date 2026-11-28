# DSH 接入

> 基于目标运行时 **0.2.2-rc.3**（commit `39163dd30f703a79079e2d2446545cff3c453738`）。
> 旧 0.2.1 的推断已被阶段 0 探针替换；每行证据等级区分
> **run-verified**（在本 commit 上实际运行过）、**source-checked**（只核对了源码）、
> **unproven**（尚无证明）。
>
> 现在固定的目标版本是 `scripts/target-dsh-version` 里的 commit（0.2.2-rc.5）；下面的结论是在 rc.3 上
> 得出的，没有逐条在 rc.5 上重跑。探针代码和逐项证据不在本仓库，本文件只留结论。

## Owner 裁定（2026-11-16，在探针结论之上）

- **Python 接入：按「能」推进。** 接入机制有运行证据（自带 provider + 普通工具，持久状态语义完整）。
  探针记录的「同 uid 的 runtime 可读凭据文件」是 DSH 本身的特性：DSH 的写权限规则（`sandbox`）只管写不管读（macOS Seatbelt
  默认允许、只禁写；`packages/sandbox/sandbox-local/README.md`），DSH 自带的 bash、Node PTC 同样如此。
  本项目暂不处理；容器隔离时天然不存在。见 `invariants.md` 第 2 条的说明。
- **Python 执行走 native 模式下本项目自己的工具，不走内置 PTC**（内置 PTC 只接受 TypeScript）。
  给模型的工具只保留少数几个（执行代码、complete、give_up、查 history）；真实能力作为 SDK function
  写进 system prompt / 渐进发现，不注册成工具 schema。
- **单一出口：按「能（需插件守卫）」推进。** 探针测的是 DSH 自带工具的默认行为；模型只看得到本项目
  自己的工具；大小上限只在 command center 的出口函数一处实现，`tools/post-execute` 等处不再重复截断。读写文件等工具大多由本项目重写。

## 目标版本的既有能力

- **两种工具模式**：`tools.mode: native | ptc`，整个 agent 二选一。ptc 模式下线上只有
  `run_code`（参数 `code` + `description`），工具经 `ctx.ptcRuntime` 这个 capability seam
  交给 provider 执行。内置 provider `dsh-ptc-runtime-node` 只声明 `language: 'typescript'`；
  `dsh-tool-executor-ptc` 在 schema 投影时拒绝非 TypeScript provider（探针运行证据：
  `unsupported PTC runtime language "python"; use a TypeScript provider`，
  `packages/core/tool-executor-ptc/src/ptc.ts:89-92`）。**Python 没有官方 provider，内置 PTC
  consumer 也不接受它。**
- **context 管理**：内置 `compaction-basic` 是摘要式压缩；surface 支持
  `compaction/prune`（log-only 影子价格）+ 紧随其后的 surface `replace`，可以承载**无摘要**
  换出（探针 P3 运行验证：两块、固定长度占位、重复扩展、原文找回、日志重建请求一致）。
- **结束控制**：`agent/turn-stopping` 是 `Promise<void> | void`，**没有 veto**；在 hook 里
  `agent.steer(...)` 会把消息送进同一 turn 的下一个 step（探针 P4 运行验证）。
- **持久程序状态**：provider 的 `stateOwner` 是调用方对象身份；内置 TS provider 在内存里保留
  owner 的状态，`release(owner)` 释放，进程重启不保留（P2 用探针 provider 验证了同一语义）。

## Watt 图的规则 → 目标版本接入点

| Watt v2 规则 | 目标入口 | 证据等级 | 证据 | 限制 |
|---|---|---|---|---|
| prepare_user_input | `agent/pre-step`（`packages/core/agent/src/runtime-types.ts:351`，`agent-loop/src/agent.ts:303`） | source-checked | — | 未运行；payload 是 claimed messages + turn/step/signal |
| 调模型前的插件、硬限制 | `agent/request`（`runtime-types.ts:374`，`agent.ts:637`）；系统提示走 `system-prompt/assemble`（`system-prompt/src/index.ts:31`） | source-checked | — | 未运行 |
| PTC 执行 | ptc 模式 `run_code` + `ctx.ptcRuntime`（`ptc-runtime/src/index.ts`）；探针自带 Python provider 走 resolve/run/release | run-verified（provider seam + 普通工具管线） | P2 | 内置 PTC consumer 拒绝 Python；无正式 consumer 选型 |
| 每步只执行第一个工具调用 | `tools/pre-execute`（`tools/src/events.ts:18`） | source-checked | — | 可用 `PreToolDecision` 拒绝，未运行 |
| 普通消息不结束，只有 complete / give_up 才结束 | `agent/turn-stopping` + `agent.steer`（`runtime-types.ts:418`；`agent-loop/src/agent.ts:184-186,400-406`） | run-verified | P4 | 无 veto；hook 在每个自然停止边界触发；续步次数必须由插件自己限制 |
| goal 替代（跨 turn 续跑） | `goal-round-driver` 在 `agent/pre-step` 续跑（`packages/goal/goal-round-driver/src/index.ts:387`） | unproven | P4 只证明未加载 goal | 同 turn steer vs 新 turn 续跑的语义差异见 P4 证据；本阶段不实现 |
| finish 出错回 agent | 工具异常 → `tool/result` error → 下一请求 | run-verified（异常文本进入下一请求） | P5 | 未测具体 finish 工具 |
| 外层 coordinator | 子代理 | unproven | — | 不考虑实现，除非后续 feature |
| 上下文换出 | `compaction/prune` + surface `replace`（`session/src/surface.ts`；`compaction/src/types.ts`） | run-verified | P3 | DSH 不守卫“当前 user”与 tool 配对；60%→20% 水位与保留 cycle 数未测 |
| 单一出口 | native 工具返回 / 异常（`agent-loop/src/agent.ts#buildRequest`：`messages = session.deriveMessages()`） | run-verified | P5 | 工具结果直接进入 messages，200k 字符不截断；见下节 |

## 单一出口与大小上限（不变量 1）

阶段 0 在 native 基线上（确定性 mock 模型）实测：

- 工具**返回**的文本、工具**异常**的文本会出现在下一轮模型请求里（`messages` 直接携带，
  与 `session.deriveMessages()` 一致）。
- 子进程 stdout、工具写入普通文件的内容**不会**自动进入 context；只有工具作为结果返回的
  内容才会。
- 返回 200,000 字符的文本时，下一请求里**仍是 200,000 字符**：本配置没有截断/spill
  （目标版本有 `spill` 系列包，但本探针未加载）。
- PTC 的 `log` / `return` 是 PTC 模式独有的出口，源码里有字节预算与截断标记
  （`tool-executor-ptc/src/ptc.ts`）；**本探针没有运行 PTC 模式**，所以这两条是
  source-checked，不是运行证据。

结论：native 路径存在**直接旁路**且**没有大小上限**，所以当前配置**不满足不变量 1**，
也还不能声称组合方案已收口。需要正式插件统一收集输出并设置固定上限（或加载 spill/裁剪策略）
之后才能重新判定；本阶段只提出建议，不改不变量。

## 阶段 0 三个问题与附带问题的结论

| 问题 | 结论 | 依据与边界 |
|---|---|---|
| Python 能否接入 | **要换方案** | PtcRuntime seam + 普通工具管线可以承载持久 Python（跨 cell、同 owner 跨 turn、跨 session 隔离、release/重启丢失均有运行证据）；内置 PTC 拒绝 Python；**同 uid 的 interpreter 能读假凭据文件**，不变量 2 在无文件隔离的路径上不成立 → 需要凭据边界方案（P2） |
| 无摘要换出能否承载设计第 1 部分 | **能（需插件守卫）** | `compaction/prune` + surface `replace` 一次批量提交两块；占位固定长度；日志重建请求与实时请求一致；负对照都能被比较器发现；DSH 不拒绝吞当前 user/拆 tool 配对 → 插件必须自己守卫（P3） |
| 结束控制能否明确语义 | **能（无 veto）** | hook 不能否决自然结束；一次 `agent.steer` 后同一 turn 继续一步并正常结束；取消/错误路径有事件证据；goal 因 hook 已够用而未启用（P4） |
| 单一出口/上限 | **要换方案** | 工具结果/异常直接进 context、200k 不截断；PTC log/return 仅源码核对（P5） |

## 两套 DSH

- **开发环境**：作者日常工作用的旧 DSH（home 在 `~/.dsh`），本项目的插件不装进去。
- **目标运行时**：单独的一份 DSH checkout（`WATT_CODE_TARGET_DSH`，`scripts/setup.sh` 默认放在
  `~/.cache/watt-code/dsh`），`DSH_HOME=…/.dsh-home`，profile `watt-code`，web 使用独立回环端口；
  启停命令见 `README.zh.md` 的“快速开始”，不自动升级。
- 阶段 0 探针**不**使用交付 HOME 或旧 HOME：每次 `mktemp -d` 建临时 PROBE_ROOT，只含假凭据，
  `env -i` 白名单，确定性 MockAdapter，运行前核对目标 commit 与干净工作树。旧 DSH 未安装任何
  探针/插件（不变量 4）。

## 许可证

DSH 为 MIT，本项目也是 MIT。从 DSH 改写过来的代码和它的许可证声明见 `THIRD_PARTY_NOTICES.md`。
