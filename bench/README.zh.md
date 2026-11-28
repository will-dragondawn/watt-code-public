# watt-bench：本机配置

[English](README.md)

评测台代码里不写本机路径；和机器有关的设置全部来自环境变量，运行数据和本机配置放在仓库外。

## 环境变量

| 变量 | 必需 | 默认 | 作用 |
|---|---|---|---|
| `WATT_CODE_TARGET_DSH` | 开比赛时必需 | — | 目标 DSH 的 checkout，和 `scripts/deploy.sh` 用的是同一个变量。它的 `.dsh-home/.credentials.yaml` 会复制进每位参赛者的 `DSH_HOME`。 |
| `WATT_BENCH_HOME` | 否 | `~/watt-bench` | 本机数据：`runs/`（比赛目录）、`cache/`（仓库列表等缓存）、`gold.json`（哪些题连官方答案都判不过，比赛中自动核查）、`providers.json`（见下）。不能放在 `/tmp` 一类临时目录里：参赛者在写权限规则下也能写那里。 |
| `WATT_BENCH_JUDGE_HOST` | 判分和建题目集时必需 | — | 跑官方 SWE-bench 判分的机器，写 `ssh` 能直接连上的主机名或别名（要能免密登录）。不设时网页上建题目集、判分不可用。 |
| `WATT_BENCH_JUDGE_ROOT` | 否 | `swebench-eval` | 判分机上的目录，相对于登录用户的 home。 |
| `WATT_BENCH_SEMANTIC_DIR` | 比赛里有 `watt-code` 参赛者时必需 | — | 放语义服务 `config.toml` 的目录（平时用的是 `~/.watt-code/semantic`）。开赛时这份配置被复制到比赛目录（权限 600），评测台在那里起一份本场专用的语义服务，并在 `watt-code` 的第一个会话前登记为 `semantic`；比赛结束或停止时停掉。没设就拒绝开赛。它的用量记在比赛目录的 `semantic/usage.jsonl`，不在会话日志里，报告里单列。 |

runtime Python 不用配：和 `scripts/deploy.sh` 一样，按 `scripts/runtime-python-version` 用 `uv python find` 在 `~/.cache/watt-code/python` 里找，再用 `scripts/runtime_env.py` 取按 `packages/runtime/requirements.lock` 建的环境（`~/.cache/watt-code/runtime-env/<锁文件哈希>`，没有就当场建，要联网）。没装过就先跑一次 `scripts/deploy.sh`（或照它的方式 `uv python install`）。

启动：

```bash
WATT_CODE_TARGET_DSH=<目标 DSH checkout> WATT_BENCH_JUDGE_HOST=<判分机> python3 -m watt_bench.server --port 8765
```

在 `bench/` 目录下运行。终端会打印 `watt-bench: http://127.0.0.1:8765/?token=…`，用浏览器打开这个完整地址（令牌只在这次启动有效，重启后要打开新打印的地址）。参赛者也能访问 127.0.0.1，所以没有令牌的请求一律被拒；不要把这行输出写进参赛者能读到的文件。

同一台机器上可以同时开多场比赛；它们对判分机的调用由 `$WATT_BENCH_HOME/judge-host.lock` 排队，一次一个。

## 判分机（前置条件，评测台不负责安装）

判分机要事先由人配好，评测台只通过 `ssh` 使用它。

### 要求

- Linux x86_64，装好 Docker；登录用户在 `docker` 组里（不用 sudo 就能跑 `docker ps`）。
- 本机能免密 `ssh <WATT_BENCH_JUDGE_HOST>`（例如在 `~/.ssh/config` 里配别名和密钥）。
- 能访问 GitHub、PyPI、Docker Hub 和 HuggingFace（建镜像、下数据集要用）。
- 磁盘：每道题的环境镜像约 4–11GB。评测台判完一道题就删掉它的镜像，同时只留正在判的那一道；镜像下次用到再建，所以每次判分都要几分钟建镜像。

### 一次性安装

在判分机上（目录名以 `swebench-eval` 为例，换了名字就设 `WATT_BENCH_JUDGE_ROOT`）：

```bash
python3 -m venv ~/swebench-eval
~/swebench-eval/bin/pip install 'swebench==5.0.2' datasets
git clone https://github.com/SWE-bench/swe-bench-tasks.git ~/swebench-eval/swe-bench-tasks
```

已核实可用的组合：Python 3.12、swebench 5.0.2、datasets 5.2，Docker 29。

装完后目录里应有：

- `bin/python`：上面的 venv；
- `swe-bench-tasks/`：每道题的 Dockerfile 和评测脚本。判分时会被 checkout 到题目集记录的 commit，不要在里面改东西；
- `bench-code/`、`bench-runs/`：评测台运行时自己建，不用管。

### 验证

在本机 `bench/` 目录下：

```bash
WATT_BENCH_JUDGE_HOST=<判分机> python3 -c "from watt_bench import panda_link; print(panda_link.reachable()); print(len(panda_link.list_repos()['repos']))"
```

打印 `True` 和仓库个数就说明连通、venv 和 `swe-bench-tasks` 都可用。端到端核对判分用 `python3 scripts/test.py --tag panda`（会在判分机上真跑一次官方判分）。

### 评测台怎么用它（接口）

只有 `ssh` 和 `scp`，没有常驻服务：

1. 每次调用前把本机的 `bench/watt_bench` 复制到判分机的 `$WATT_BENCH_JUDGE_ROOT/bench-code/`；
2. 用 venv 的 Python 运行其中一个模块，结果是打印到 stdout 的一行 JSON，出错时退出码非 0、原因在 stderr：
   - `python -m watt_bench.panda.make_problem_set --tasks <swe-bench-tasks> --size N --seed S <仓库…>`：抽题目集，只返回剥离后的字段（题面、base commit、环境配方），不含测试补丁和答案；
   - `python -m watt_bench.panda.make_problem_set --tasks <swe-bench-tasks> --list-repos`：每个仓库的题数；
   - `python -m watt_bench.panda.judge --predictions <文件> --dataset … --revision … --tasks … --tasks-commit … --run-id … --out <目录>`：用官方 `swebench eval` 判一次尝试，返回官方报告。predictions 先用 `scp` 传到 `bench-runs/<比赛>/<参赛者>/<题>/`。

测试补丁、gold patch 和 FAIL_TO_PASS 列表只在判分机上读，不回到本机。

### 库题（Commit0）

题目集的来源可以是 Commit0（`wentingzhao/commit0_combined`）：每题是一个被清空函数体的库，参赛者按仓库里的文档把它实现出来，判分看参考实现的测试能过多少条。和 SWE 题不同的地方：

- **题库清单和选题**也在判分机上取（`watt_bench.panda.catalog`、`watt_bench.panda.fetch`），只带回剥离后的字段；清单缓存在 `$WATT_BENCH_HOME/cache/catalog-<来源>-<数据集版本>.json`，网页上点“刷新”才重取。判分机第一次列清单要给每个库做一次不含文件内容的 `git fetch`（放在 `work/commit0-repos/`）。
- **建题目集**：网页“＋ 新建题目集”，或命令（在 `bench/` 目录下）：

  ```bash
  WATT_BENCH_JUDGE_HOST=<判分机> python3 -m watt_bench.problem_sets create --source commit0 --name "<名字>" [--parent <已有题目集 id>] commit-0/dnspython commit-0/jinja
  ```

  打印新题目集的 id；同名同题再建一次得到同一个 id 并提示 `already exists`，不覆盖。
- **判分**（`watt_bench.panda.library_judge`）：照 Commit0 的做法在参考提交上建这个库的镜像（基础镜像 `watt-bench.library-base`，每个库约 1.1–1.8 GB），把参赛者的源码目录换进去，断网跑测试，每条 60 秒、整次 30 分钟。只数参考实现在同一镜像里也能通过的测试；回到本机的只有几个计数。一个库所有参赛者判完就删它的镜像。镜像以外的状态（参考通过集）在判分机的 `work/library-judge/`。
- 测试文件、参考实现和 `reference_commit` 只在判分机上；本机的工作目录是一个只有一个提交、没有测试目录的新仓库。

## 模型 provider 插件（可选）

DSH 自带的模型不用配。要用 DSH 没带、由第三方 provider 插件提供的模型时，写 `$WATT_BENCH_HOME/providers.json`。这个文件和插件的登录状态都是本机的，不进仓库。

先准备一个 provider home（一个普通的 `DSH_HOME` 目录，例如 `$WATT_BENCH_HOME/provider-home`）：在里面建一个 profile（例如 `providers`），把插件装进这个 profile，再用 DSH 按插件的说明登录一次，使登录状态落在 provider home 里。

```json
{
 "v": 1,
 "home": "~/watt-bench/provider-home",
 "profile": "providers",
 "models": [
  {"value": "<provider>/<model>", "name": "<显示名>", "provider": "<分组名>", "description": ""}
 ],
 "plugins": [
  {
   "id": "<插件在 DSH 配置里的 id>",
   "package": "<npm 包名>",
   "entry": "lib/index.js",
   "model_providers": ["<provider>"],
   "config": {},
   "state": "plugins/<插件的状态目录>",
   "settings_file": "<状态目录里的设置文件>",
   "settings": {}
  }
 ]
}
```

- `models` 出现在网页的模型下拉框里（排在内置模型之后）。
- 模型值以 `model_providers` 里的某个 provider 开头时，这场比赛用这个插件：开赛时把 provider home 里该 profile 的 `node_modules` 复制进比赛目录（插件版本记进 `run.json`），每位参赛者的配置里插入同一份插件配置。这属于比赛设置，不属于参赛者的 patch。
- 每位参赛者 `DSH_HOME` 里的 `state` 目录链接到 provider home 的同一目录，token 刷新只落在一处；所以要链接整个目录，不能只链接其中一个文件。
- `settings` 会在开赛时写进 `state/settings_file`。用它关掉插件自带的联网工具（比如托管的网页搜索），否则参赛者能绕过评测台对联网工具的禁用。
- 开赛时检查插件已装、`state/auth.json` 存在，否则拒绝开赛。

装插件时如果 pnpm 报 `ERR_PNPM_ADDING_TO_ROOT`，在 profile 目录下的 `.npmrc` 里加一行 `ignore-workspace-root-check=true`。
