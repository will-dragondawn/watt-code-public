# 愿景与实验设计

[English](vision.md)

## 初心
把主 agent 的 context window 压榨干净，换来更聪明、更省钱、更长的 task horizon。一个人能赢的不是全面性，而是 context 效率这个窄切口。

目标不是“证明自己对”，而是**查清楚是不是对的**。

## 假设与指标
1. 主 agent 的**运行中 context** 增长更慢、峰值更低、最终更小。
   - **主指标**：每个 cycle 记录一次主 agent 的 context 大小，看增长斜率、峰值、最终大小。不是总 token。
2. 在此前提下，质量相同或更好。→ SWE-bench Lite 的 % Resolved。**这是核心论点。**
3. 速度与总成本两个方向都可能（单次调用更快，但渐进披露需要更多轮次；子代理阅读会抬高总 token）。→ 总耗时、LLM 调用次数、总 token、成本：只记录，不作为优化目标。

佐证（要用自己的数据验证）：Chroma 的 Context Rot 研究（2025-07，18 个模型）发现输入越长表现越不可靠，即使是简单任务。

## 评测：SWE-bench Lite
- 公开排行榜，做完可以提交（按 SWE-bench/experiments 仓库的说明）。
- **开发集**：二三十个环境轻、测试快的任务，日常迭代只跑这些。**保留集**：其余任务不拿来调参，只在阶段节点整批跑。
- **做题环境和判分环境分开。** 做题（日常开发）在本机：`git checkout` 题目 commit + 每题一个 uv venv，依赖照 SWE-bench 5.x 每道题的官方 Dockerfile / eval.sh 装（4.x 的安装说明表已过时）；本项目的工具从仓库直接加载，不进任何镜像。判分只用最终 patch，交给官方判分工具（判分机上的 Docker，或 sb-cli 云端），批量跑。开发集额外要求“在本机装得上”（Apple Silicon 上老 Python / 老依赖常装不上）。本机通过不等于判分通过，分数只认官方工具。
- 对照组：DSH 原生模式、DSH 自带 ptc 模式（TypeScript；可选持久模式，与本项目对齐“持久状态”这个变量）；本项目：native 模式 + 插件（自己的 Python 执行工具）。同一个 harness、同一个模型，只切换插件；比较时注明对照组写 TypeScript、本项目写 Python。Claude Code 作为外部参照。

## 关键决定
- **做成 DSH 插件，不另写 harness，不替换 agent loop。** 外层循环、会话、权限、子代理、UI、无头运行都用 DSH 的；我们只做 context 相关的插件。
- **command center 与题目代码分开。** command center 用本项目固定的 Python 版本，日常工作是读写代码文本；要运行题目代码或测试时，由 command center 里的工具以子进程在题目自己的 venv 里跑，结果回到 command center 的变量里。不把 command center 塞进题目环境，避免能力随题目的 Python 版本失效。
- **本地优先，不用 E2B 沙箱。** 例外是 SWE-bench 任务容器。沙箱设计已存档（`deferred-designs.md`）。
- 高频工具常驻系统提示（不会被换出，缓存友好），低频工具渐进发现；用记录下来的调用频率调整。

## 阶段
0. **探针（半天）**：最小常驻 Python command center 做成 DSH `ptc-runtime` provider；确认 compaction 插件 / surface replacement 能承载“换出不做摘要”；`agent/turn-stopping` 能否否决结束；用 DSH Python SDK 无头跑通一个 SWE-bench Lite 任务。
   - **已完成（2026-11-16）**：内置 PTC 只接受 TypeScript → Python 执行改走 native 模式下的自有工具；换出能挂在 `compaction/prune` + surface `replace` 上；`agent/turn-stopping` 不能否决、可用 `agent.steer` 续步。SWE-bench 无头运行拆出，未在本阶段做。
1. **曳光弹 + 评测台**：先在本项目框架下重做 coding agent 的基石能力——读、写、改文件，搜索，在题目环境里跑命令和测试（command center 里的工具，以子进程运行）；做不出来就在这里暴露。然后开发集跑通，记录指标，跟两个对照组比较。
2. **Watt 核心 context 技术**：工具常驻 + 渐进发现；换出（cycle、两个换出块、60% 触发压回 20%、history 找回工具）；长任务与“早期埋一条约束”测试。
3. **阅读与呈现**：阅读子代理；代码视图（以 ast-outline 或 Reveal 为底座，补函数体内多层折叠、扩展选区、块移动、编辑守卫）。
4. **Kernel²（kernel square，非第一优先，基石能力做完之后）**：在 command center 里驱动题目环境中的运行时，拿到读代码拿不到的信息。分两档：
   - **探查运行**：agent 写一小段 Python（import 模块、看对象的真实类型和源码、用某个输入调一下函数），工具以一次性子进程在题目 venv 里跑，结果回到 command center 变量。与跑测试同一机制，不常驻、不跨进程传对象。
   - **有状态 debug 工具**：以 debug 模式起题目代码的子进程并让它常驻、停在断点上，按 agent 的指令查看变量和运行时真实实现（`inspect` 在被调试进程里执行），用完再结束。底座 debugpy + DAP。
