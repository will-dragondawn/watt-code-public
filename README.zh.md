# Watt Code

[English](README.md)

Watt Code 是一组 [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)（DSH）插件，
让它的 coding agent 在一个常驻的 Python runtime 里做本地的 programmatic tool calling。
做它是为了检验作者另一个项目 Watt 里的一些想法在实际中是否成立。它是一次验证，不是一个产品。

一段随手录的演示（点击到 YouTube 观看）：

[![Watt Code walkthrough on YouTube](https://img.youtube.com/vi/omb1ly5NOqc/maxresdefault.jpg)](https://youtu.be/omb1ly5NOqc)

这些设计背后的理由，有一篇长文（英文）：[The less obvious reasons for programmatic tool calling](https://will-dragondawn.github.io/watt-code-public/less-obvious-reasons.html)。

## 在验证什么

**本地的 programmatic tool calling（local PTC）。** 模型不再一步发一个工具调用，而是写一段 Python；
代码在你自己的机器上、由插件管理的进程里运行。只有代码交给 `show_to_llm` 的内容才回到模型的
context。

**函数，不是工具。** 传统 agent loop 里以工具出现的东西，在这里是 command center 里的 Python 函数：
coding agent 必备的内置函数（`sh`、`sh_bg`、`read_file`、`write_file`、`edit_file`），和 service 登记
进来的函数（`svc.<名字>`）。它们是同一类东西，模型在自己的代码里调用。模型手里的工具只有四个，只和
生命周期有关：`execute_code` 执行代码，`wait`、`complete`、`give_up` 是三个出口。

**runtime 是常驻的。** 这个进程在整段对话里一直活着，由此有两点：

- 它的内存是工具和模型之间的一层缓冲。大的结果留在变量里，不进 context，要用时直接取，不用重新拿。
- 代码有延续性。agent 在整段对话里写的是一个长程序，而不是很多各自从零开始的短程序。

DSH 自己也有一个实验性的持久模式。这里的想法比它更早：Watt 需要一个常驻的 sandbox 来支撑对话，
这个项目是把这个想法放到一个有客观分数的任务上去试。

**为什么选 coding。** coding 有现成的 benchmark，可以直接用，评判也客观。别的领域没有真实的任务集，
很难说一个想法到底有没有用。

**为什么基于 DSH，又为什么不用 DSH 自带的 PTC。** DSH 适合开头：外层循环、会话、权限和界面都用
DSH 的，我们只做和 context 有关的部分。DSH 自带的 PTC 跑的是 TypeScript，而我们以前的实现是
Python，目标是用尽量少的重写把想法验证掉。自己写执行这条路，也能看出它和官方实现相比站不站得住，
并且留出空间去试和 DSH 不一样的做法：

- 函数怎么被发现（内置函数写在 system prompt 里，service 的函数要用时用 `svc.help` 查）；
- 外部服务怎么登记、怎么从 runtime 里调用；
- 旧的 context 整段换出，而不是压缩成摘要（[86 秒的讲解视频](https://youtu.be/z2oD8yocbnM)）；
- 什么时候换出、换到多少（水位）。

**一种工作方式。** 第二个目的是实用的：作者把它当作日常工作的底座，换掉了原来的那套，以前写的插件
和新想接的能力都以 service 的方式接进来。

## Service

service 是 runtime 之外一个长期运行的单元，给 agent 提供某种能力；它的函数在 command center 里以
`svc.<名字>` 出现。service 不一定是 MCP 服务，目前有两种来源：一个 URL 上的 MCP 服务，和另一个
DSH 插件在宿主进程里提供的函数。

不管来源是哪种，service 的函数都是有类型的。runtime 按 service 声明的 schema，给每个函数生成 request
类型和 response 类型，调用时按类型检查。service 给函数、类型和每个字段写的说明都保留下来，所以模型用
`svc.help` 就能知道一个类型是做什么的、每个字段是什么意思。

作者日常在用的有四个：

| Service | 做什么 | 状态 |
|---|---|---|
| 任务管理 | 任务、计划和证据，文件放在仓库之外 | 在用，未公开：它依赖作者自己服务器上的数据库和对象存储 |
| seat 与通信 | 在 DSH 里创建不同角色的 agent，让它们互相通话，并给通话定规则 | 在用，未公开 |
| Serena | 符号级的代码导航和编辑 | 通过一个单独的 shim 接入，不在本仓库 |
| 语义服务 | 由另一个模型读长文本，回答时带行号出处 | 在本仓库，可选 |

语义服务在 coding 里用处有限。它对分析 agent 自己被换出的 context 可能更有帮助，而这件事 agent 用
`rg` 和 `read_file` 也能做。在下面报告的那些评测运行里它是开着的，agent 没有调用过它。

## 目前的发现

假设是：更小、增长更慢的 context 能保持或提高质量，至少和 DSH 的原生模式相比是这样。目标和指标见
`docs/vision.zh.md`。目前的数据只有一轮、每格一次运行，报告里写明了哪些结论还下不了：

- [Commit0 库题评测，2026 年 11 月](https://will-dragondawn.github.io/watt-code-public/reports/commit0-library-eval.zh.html)：测试对 agent 隐藏，
  DeepSeek Flash 和 GPT 6.2 Sol。
- [案例：DeepSeek Flash 以“预算不够”为由提前收工](https://will-dragondawn.github.io/watt-code-public/reports/case-study-deepseek-flash-early-wrap-up.zh.html)：
  模型看不到 context 用量时会怎么做，看得到之后有什么变化。

`bench/` 是产出这些数据的评测台：让 DSH 原生模式、DSH 自带的 ptc 模式和 Watt Code 在同样的题目上
比赛。判分需要另一台装了 Docker 的 Linux 机器，见 `bench/README.zh.md`。

## 局限

Watt Code 建在 DSH 之上，DSH 在权限上是什么样，这里就是什么样。

- **读不受限制。** 和 DSH 一样，agent 的代码能读到工作目录之外的文件。
- **写只有两档。** runtime 要么在“workspace write”下启动（只能写工作目录之内），要么在
  “full access”下启动（不限制）。在 macOS 上，浏览器自动化和录屏需要 full access。
- **没有虚拟机或容器。** DSH 的“sandbox”设置只是规定一个进程能往哪里写，不是一个隔离的环境。
  真正的隔离是有意没做：实现起来有难度，还会拖慢性能、让数据传递变复杂，那样和 DSH 原生模式比
  就不公平了。现阶段要回答的问题是这个想法成不成立。
- **只支持 macOS，一个 DSH 版本。** 只在 macOS 上跑过，并且只对一个固定的 DSH commit 验证过（见下）。
  Linux 现在跑不了：插件靠 macOS 的 libproc 识别它管理的进程，其余部分在 Linux 上也没试过。
  Windows 预计不能用。

## 快速开始

| 工具 | 版本 |
|---|---|
| git、python3 | 较新的版本即可 |
| node | 24.9 或更新（DSH 的要求） |
| pnpm | 11 |
| [uv](https://docs.astral.sh/uv/) | 把 runtime 专用的 Python（`scripts/runtime-python-version`）装到 `~/.cache/watt-code/` 下，不进 `PATH` |
| DeepSeek API key | 模型用 |

```sh
git clone <本仓库> watt-code && cd watt-code
bash scripts/setup.sh
```

`setup.sh` 把固定版本的 DSH 克隆到 `~/.cache/watt-code/dsh`（设 `WATT_CODE_TARGET_DSH` 可以换位置），
构建它，并建一个 `watt-code` profile。最后它会打印 API key 放在哪，以及启动命令。

有一步需要 `sudo`，要你自己执行，每台机器一次：

```sh
sudo mkdir -m 700 /opt/wc && sudo chown "$USER" /opt/wc
```

`/opt/wc` 放 runtime 和 service 中转的 unix socket。它是 Watt Code 唯一放在 `~/.cache/watt-code` 和
`~/.watt-code` 之外的东西：macOS 把 socket 路径限制在 104 字节以内，放在 home 目录下可能超长，所以
用了一个短的固定位置。这个目录必须是真实目录、属于你、权限 700，否则 runtime 拒绝启动。

然后启动：

```sh
WATT_CODE_TARGET_DSH="$HOME/.cache/watt-code/dsh" bash scripts/deploy.sh
```

打开它打印的 URL。停掉 DSH 和它建的所有 runtime：

```sh
python3 scripts/stop.py
```

Watt Code 的 DSH home 在 `~/.cache/watt-code/dsh-home/<checkout 目录名>`。它拒绝装进 `~/.dsh`，
所以已有的 DSH 环境不会被动到。

这个 home 里只有一个 profile `watt-code`，里面只有一个 preset “Watt Code single-entry agent”。DSH 自带的
preset（standard、ptc、minimal、cordis）在这个 profile 里是关掉的，所以这里的每个会话都是 Watt Code 会话。

不要往这个 profile 里加不带 Watt Code 插件的 preset。插件不检查一个会话用的是哪个 preset，它靠的是
“这个 profile 里只有 Watt Code 的 preset”。别的 preset 的会话只是一个普通的 DSH 会话，没有
`execute_code`，也没有 runtime；但页面照样给它显示 runtime 选择框和其他 Watt Code 控件，这些控件对它
不起作用，而且因为没有选中的 runtime，发送可能一直被锁住。Watt Code 的会话不受影响。要用 DSH 自带的
preset，请用你自己的 home 运行 DSH。别的插件提供的 preset，只要挂上了 Watt Code 插件，在这里可以正常用。

同样的原因，不要让这个 profile 用一个已经有会话的旧 home：那些用 DSH 自带 preset 建的会话，在这些
preset 被关掉之后打不开。

## 支持的 DSH 版本

插件只在一个 DSH commit 上验证过，记在 `scripts/target-dsh-version`（tag `dsh-v0.2.2-rc.5`）。
别的 commit `deploy.sh` 会拒绝。更新的 DSH 仍然能加载这些插件，但它的 system prompt 之后改过，
在那里省下的 context 更少。仍要在别的版本上启动，就设 `WATT_CODE_ANY_DSH=1`。

## 语义服务（可选）

它是一个单独的进程，有自己的模型设置。不配它，其余功能照常，只是 agent 没有 `svc.semantic`。

建 `~/.watt-code/semantic/config.toml`（权限 600）：

```toml
base_url = "https://api.deepseek.com/beta"
model = "deepseek-flash"
api_key = "sk-..."
context_window = 1000000
```

在 `packages/semantic-service` 目录下用 `python -m semantic_service` 启动，Python 环境按该目录的
`requirements.lock` 建。它只监听 127.0.0.1，并打印自己的地址。在 Watt Code runtime 面板的
Services tab 里，把这个地址登记成名为 `semantic` 的服务。

## 开发

Python 代码只用标准库；TypeScript 工具链（`tsc`、`oxlint`、`tsx`）来自 DSH checkout，所以本仓库
没有东西要装。

```sh
export WATT_CODE_TARGET_DSH="$HOME/.cache/watt-code/dsh"
python3 scripts/build.py                        # 构建插件，产物在 packages/dsh-plugin/dist/
python3 scripts/test.py                         # 约定检查、tsc --noEmit、unit 测试
python3 scripts/test.py --tag target-dsh        # 加上对 DSH checkout 的集成测试
ruff check --config packages/runtime/pyproject.toml .
ruff format --check --config packages/runtime/pyproject.toml .
python3 scripts/lint_ts.py
```

有些测试要自己起一个 Python 3.14，默认找 Homebrew 装的那个
（`/opt/homebrew/opt/python@3.14/bin/python3.14`）；用别的就设 `WATT_CODE_TEST_PYTHON`。

涉及进程、socket 和异步事件的测试怎么写，见 `docs/test-writing.zh.md`；代码为什么这样写，见
`docs/methodology.zh.md`；任何改动都不能违反的规则，见 `docs/invariants.zh.md`。
`tests/acceptance/sketches/` 里的草图存着给模型看的固定文字，测试拿代码和它们逐字比对。

## 许可证

MIT，见 `LICENSE`。用到的第三方代码和依赖列在 `THIRD_PARTY_NOTICES.md`。
