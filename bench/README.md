# watt-bench: machine setup

[中文](README.zh.md)

The bench's code holds no machine paths. Everything that depends on the machine
comes from environment variables; run data and local settings live outside the
repository.

## Environment variables

| Variable | Required | Default | What it does |
|---|---|---|---|
| `WATT_CODE_TARGET_DSH` | to start a race | — | The target DSH checkout, the same variable `scripts/deploy.sh` uses. Its `.dsh-home/.credentials.yaml` is copied into every contestant's `DSH_HOME`. |
| `WATT_BENCH_HOME` | no | `~/watt-bench` | Local data: `runs/` (race directories), `cache/` (repository lists and the like), `gold.json` (tasks that even the official answer fails, checked automatically during races), `providers.json` (below). It must not be in a temporary directory such as `/tmp`: contestants can write there even under the write-permission rule. |
| `WATT_BENCH_JUDGE_HOST` | to judge and to build problem sets | — | The machine that runs the official SWE-bench judging: a host name or alias that `ssh` reaches directly, without a password. Without it, building problem sets and judging are unavailable in the web page. |
| `WATT_BENCH_JUDGE_ROOT` | no | `swebench-eval` | The directory on the judging machine, relative to the login user's home. |
| `WATT_BENCH_SEMANTIC_DIR` | when a race has a `watt-code` contestant | — | The directory holding the semantic service's `config.toml` (normally `~/.watt-code/semantic`). At the start of a race this config is copied into the race directory (mode 600); the bench starts a semantic service there for this race only and registers it as `semantic` before the first `watt-code` session; it is stopped when the race ends or is stopped. Without the variable the race is refused. Its usage is recorded in the race directory's `semantic/usage.jsonl`, not in the session log, and is listed separately in the report. |

The runtime Python needs no setting. As `scripts/deploy.sh` does, the bench
finds it with `uv python find` under `~/.cache/watt-code/python` by
`scripts/runtime-python-version`, then takes the environment built from
`packages/runtime/requirements.lock` with `scripts/runtime_env.py`
(`~/.cache/watt-code/runtime-env/<lock file hash>`, built on the spot if
missing, which needs the network). If it was never installed, run
`scripts/deploy.sh` once (or `uv python install` the way it does).

Start:

```bash
WATT_CODE_TARGET_DSH=<target DSH checkout> WATT_BENCH_JUDGE_HOST=<judging machine> python3 -m watt_bench.server --port 8765
```

Run it in `bench/`. The terminal prints `watt-bench: http://127.0.0.1:8765/?token=…`;
open that whole address in a browser (the token is valid for this start only;
after a restart, open the newly printed address). Contestants can reach
127.0.0.1 too, so every request without the token is refused; do not write that
line of output into a file contestants can read.

Several races can run on one machine at the same time; their calls to the
judging machine queue on `$WATT_BENCH_HOME/judge-host.lock`, one at a time.

## The judging machine (a prerequisite; the bench does not install it)

A person sets up the judging machine beforehand; the bench only uses it through `ssh`.

### Requirements

- Linux x86_64 with Docker; the login user is in the `docker` group (`docker ps` works without sudo).
- `ssh <WATT_BENCH_JUDGE_HOST>` works from this machine without a password (an alias and a key in `~/.ssh/config`, for example).
- Access to GitHub, PyPI, Docker Hub and HuggingFace (to build images and download datasets).
- Disk: each task's environment image is about 4–11 GB. The bench deletes a task's image as soon as it is judged and keeps only the one being judged; an image is rebuilt the next time it is needed, so every judging spends a few minutes building.

### One-time installation

On the judging machine (with `swebench-eval` as the directory name; set `WATT_BENCH_JUDGE_ROOT` for another):

```bash
python3 -m venv ~/swebench-eval
~/swebench-eval/bin/pip install 'swebench==5.0.2' datasets
git clone https://github.com/SWE-bench/swe-bench-tasks.git ~/swebench-eval/swe-bench-tasks
```

A combination verified to work: Python 3.12, swebench 5.0.2, datasets 5.2, Docker 29.

Afterwards the directory holds:

- `bin/python`: the venv above;
- `swe-bench-tasks/`: each task's Dockerfile and evaluation script. Judging checks it out at the commit the problem set records; change nothing in it;
- `bench-code/`, `bench-runs/`: created by the bench as it runs.

### Check

On this machine, in `bench/`:

```bash
WATT_BENCH_JUDGE_HOST=<judging machine> python3 -c "from watt_bench import panda_link; print(panda_link.reachable()); print(len(panda_link.list_repos()['repos']))"
```

`True` and a number of repositories mean the connection, the venv and
`swe-bench-tasks` all work. To check judging end to end, run
`python3 scripts/test.py --tag panda` (it runs the official judging once on the
judging machine).

### How the bench uses it (the interface)

Only `ssh` and `scp`; there is no resident service:

1. Before each call, the local `bench/watt_bench` is copied to `$WATT_BENCH_JUDGE_ROOT/bench-code/` on the judging machine;
2. one of its modules runs with the venv's Python. The result is one line of JSON on stdout; on an error the exit code is non-zero and the reason is on stderr:
   - `python -m watt_bench.panda.make_problem_set --tasks <swe-bench-tasks> --size N --seed S <repositories…>`: draws a problem set and returns only stripped fields (problem statement, base commit, environment recipe), without the test patch or the answer;
   - `python -m watt_bench.panda.make_problem_set --tasks <swe-bench-tasks> --list-repos`: the number of tasks per repository;
   - `python -m watt_bench.panda.judge --predictions <file> --dataset … --revision … --tasks … --tasks-commit … --run-id … --out <directory>`: judges one attempt with the official `swebench eval` and returns the official report. The predictions are sent first with `scp` to `bench-runs/<race>/<contestant>/<task>/`.

Test patches, gold patches and FAIL_TO_PASS lists are read only on the judging
machine and never come back to this machine.

### Library tasks (Commit0)

A problem set can come from Commit0 (`wentingzhao/commit0_combined`): each task
is a library with its function bodies cleared; the contestant implements it from
the documentation in the repository, and judging counts how many of the
reference implementation's tests pass. What differs from SWE tasks:

- **The catalog and task selection** are also fetched on the judging machine (`watt_bench.panda.catalog`, `watt_bench.panda.fetch`), bringing back only stripped fields. The catalog is cached in `$WATT_BENCH_HOME/cache/catalog-<source>-<dataset version>.json` and fetched again only when "Refresh" is clicked in the web page. The first listing makes the judging machine run one `git fetch` without file contents per library (into `work/commit0-repos/`).
- **Building a problem set**: "+ New problem set" in the web page, or this command (in `bench/`):

  ```bash
  WATT_BENCH_JUDGE_HOST=<judging machine> python3 -m watt_bench.problem_sets create --source commit0 --name "<name>" [--parent <existing problem set id>] commit-0/dnspython commit-0/jinja
  ```

  It prints the new problem set's id. Building the same name with the same tasks again gives the same id and says `already exists`; nothing is overwritten.
- **Judging** (`watt_bench.panda.library_judge`): as Commit0 does, the library's image is built at the reference commit (base image `watt-bench.library-base`, about 1.1–1.8 GB per library), the contestant's source directory is swapped in, and the tests run offline, 60 seconds each and 30 minutes in all. Only tests that the reference implementation also passes in the same image are counted; only a few counts return to this machine. A library's image is deleted once all contestants are judged. State other than images (the reference pass set) is in `work/library-judge/` on the judging machine.
- Test files, the reference implementation and `reference_commit` exist only on the judging machine; the local working directory is a new repository with a single commit and no test directory.

## Model provider plugins (optional)

Models that DSH ships need no setting. To use a model DSH does not ship, served
by a third-party provider plugin, write `$WATT_BENCH_HOME/providers.json`. This
file and the plugin's login state are local and do not enter the repository.

First prepare a provider home (an ordinary `DSH_HOME` directory, for example
`$WATT_BENCH_HOME/provider-home`): create a profile in it (for example
`providers`), install the plugin into that profile, and log in once with DSH as
the plugin describes, so that the login state lands in the provider home.

```json
{
 "v": 1,
 "home": "~/watt-bench/provider-home",
 "profile": "providers",
 "models": [
  {"value": "<provider>/<model>", "name": "<display name>", "provider": "<group name>", "description": ""}
 ],
 "plugins": [
  {
   "id": "<the plugin's id in DSH's config>",
   "package": "<npm package name>",
   "entry": "lib/index.js",
   "model_providers": ["<provider>"],
   "config": {},
   "state": "plugins/<the plugin's state directory>",
   "settings_file": "<the settings file in the state directory>",
   "settings": {}
  }
 ]
}
```

- `models` appear in the web page's model list (after the built-in models).
- When a model value starts with a provider in `model_providers`, the race uses that plugin: at the start, the `node_modules` of that profile in the provider home are copied into the race directory (the plugin's version is recorded in `run.json`), and the same plugin config is inserted into every contestant's config. This is part of the race's setup, not of a contestant's patch.
- The `state` directory in each contestant's `DSH_HOME` is a link to the same directory in the provider home, so a token refresh lands in one place; that is why the whole directory is linked and not a single file in it.
- `settings` are written into `state/settings_file` at the start of a race. Use them to turn off the plugin's own network tools (hosted web search, for example); otherwise contestants can get around the bench's ban on network tools.
- At the start of a race the bench checks that the plugin is installed and that `state/auth.json` exists, and refuses the race otherwise.

If pnpm reports `ERR_PNPM_ADDING_TO_ROOT` while installing a plugin, add the
line `ignore-workspace-root-check=true` to `.npmrc` in the profile directory.
