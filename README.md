# Watt Code

[中文](README.zh.md)

Watt Code is a set of plugins for [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)
(DSH) that give its coding agent local programmatic tool calling in a persistent
Python runtime. It was built to check whether some ideas from Watt, another
project of the author's, hold up in practice. It is a validation, not a product.

A casual walkthrough (click to watch on YouTube):

[![Watt Code walkthrough on YouTube](https://img.youtube.com/vi/omb1ly5NOqc/maxresdefault.jpg)](https://youtu.be/omb1ly5NOqc)

The reasoning behind the design, at length: [The less obvious reasons for programmatic tool calling](https://will-dragondawn.github.io/watt-code-public/less-obvious-reasons.html).

## What is being checked

**Local programmatic tool calling (local PTC).** Instead of one tool call per
step, the model writes Python, and the code runs on your machine in a process
the plugin manages. Only what the code hands to `show_to_llm` goes back into
the model's context.

**Functions, not tools.** What a conventional agent loop offers as tools is
here a set of Python functions in the command center: the built-in ones a
coding agent needs (`sh`, `sh_bg`, `read_file`, `write_file`, `edit_file`) and
the ones that services register (`svc.<name>`). They are one kind of thing, and
the model calls them from its code. The model itself has four tools, and they
only mark the life cycle: `execute_code` runs code, and `wait`, `complete` and
`give_up` are the three exits.

**The runtime is persistent.** The process stays alive for the whole
conversation. Two things follow:

- Its memory is a buffer between the tools and the model. Large results stay in
  variables without entering the context, and are there to use again without
  being fetched again.
- The code has continuity. The agent writes one long program across the
  conversation, not many short ones that each start from nothing.

DSH has an experimental persistent mode of its own. The idea here is older than
that: Watt needs a persistent sandbox behind a conversation, and this project
is where that idea is tried on a task with objective scores.

**Why coding.** Coding has benchmarks that can be used as they are and judged
objectively. Other domains lack real task sets, which makes it hard to say
whether an idea helped.

**Why DSH, and why not DSH's own PTC.** DSH was a good place to start: the
outer loop, sessions, permissions and UI are DSH's, and only the context-related
parts are ours. DSH's built-in PTC runs TypeScript; our earlier implementations
are in Python, and the goal was to validate the ideas with as little rewriting
as possible. Writing our own execution path also shows whether it holds up
against the official one, and leaves room to try things DSH does differently:

- how functions are discovered (the built-in ones are described in the system
  prompt; service functions are looked up with `svc.help` when needed);
- how outside services are registered and called from the runtime;
- swapping old context out whole instead of compacting it into a summary
  ([86-second explainer](https://youtu.be/z2oD8yocbnM));
- when to swap out, and how far (the watermarks).

**A way of working.** The second aim is practical: the author uses this as the
base of daily work, in place of the previous setup, with earlier plugins and
new capabilities connected as services.

## Services

A service is a long-running unit outside the runtime that gives the agent some
capability; its functions appear in the command center as `svc.<name>`. A
service does not have to be an MCP server. There are two sources today: an MCP
server at a URL, and functions that another DSH plugin offers from the host
process.

Whatever the source, a service's functions are typed. From the schemas the
service declares, the runtime generates a request type and a response type for
every function, and calls are checked against them. The descriptions the
service wrote for each function, type and field are kept, so `svc.help` tells
the model what a type is for and what each field means.

Four services are in the author's daily use:

| Service | What it does | Status |
|---|---|---|
| Task management | Tasks, plans and evidence, with files kept outside the repository | In use, not released: it depends on a database and object storage on the author's own server |
| Seats and messaging | Creates agent roles in DSH, lets them talk to each other and sets the rules for that | In use, not released |
| Serena | Symbol-level code navigation and edits | Connected through a separate shim, not in this repository |
| Semantic service | A second model reads long text and answers with line citations | In this repository, optional |

The semantic service is of limited use for coding. It may help more with
analysing the agent's own swapped-out context, which the agent can also do with
`rg` and `read_file`. In the benchmark runs reported below it was running and
the agent did not call it.

## What has been found so far

The hypothesis is that a smaller, slower-growing context keeps or improves
quality, at least compared with DSH's native mode. Goals and metrics are in
`docs/vision.md`. The data so far is one round with one run per cell, and the
reports say what cannot be concluded from it:

- [Commit0 library tasks, November 2026](https://will-dragondawn.github.io/watt-code-public/reports/commit0-library-eval.html):
  tests hidden from the agent, DeepSeek Flash and GPT 6.2 Sol.
- [Case study: DeepSeek Flash wrapping up early because its "budget" is running out](https://will-dragondawn.github.io/watt-code-public/reports/case-study-deepseek-flash-early-wrap-up.html):
  what the model does when it cannot see its context usage, and what changed
  once it could.

`bench/` holds the harness that produced them. It races DSH's native mode, DSH's
own ptc mode and Watt Code on the same problems, and needs a separate Linux
machine with Docker for judging; see `bench/README.md`.

## Limits

Watt Code is built on DSH, and what is true of DSH's permissions is true here.

- **Reads are not restricted.** As in DSH, the agent's code can read files
  outside the working directory.
- **Writes have two settings.** A runtime starts under "workspace write" (writes
  only inside the working directory) or "full access" (no restriction). Browser
  automation and screen recording need full access on macOS.
- **There is no virtual machine or container.** DSH's "sandbox" setting is a
  rule about where a process may write, not an isolated environment. Real
  isolation was left out on purpose: it is hard to build, and it costs
  performance and adds plumbing, which would make a comparison with DSH's native
  mode unfair. At this stage the question is whether the idea works.
- **macOS only, one DSH version.** It has been run only on macOS, and against
  one pinned DSH commit (below). Linux does not work as it is: the plugin
  identifies the processes it manages through macOS's libproc, and nothing
  else has been tried there. Windows is not expected to work.

## Quick start

| Tool | Version |
|---|---|
| git, python3 | any recent version |
| node | 24.9 or newer (DSH's requirement) |
| pnpm | 11 |
| [uv](https://docs.astral.sh/uv/) | installs the runtime's own Python (`scripts/runtime-python-version`) under `~/.cache/watt-code/`; nothing is added to `PATH` |
| A DeepSeek API key | for the model |

```sh
git clone <this repository> watt-code && cd watt-code
bash scripts/setup.sh
```

`setup.sh` clones DSH at the pinned commit into `~/.cache/watt-code/dsh`
(set `WATT_CODE_TARGET_DSH` to put it elsewhere), builds it and creates a
`watt-code` profile. It then prints where to put your API key and the command
that starts everything.

One step needs `sudo`, so you run it yourself, once per machine:

```sh
sudo mkdir -m 700 /opt/wc && sudo chown "$USER" /opt/wc
```

`/opt/wc` holds the unix sockets of the runtimes and of the service relay. It
is the one thing Watt Code keeps outside `~/.cache/watt-code` and `~/.watt-code`:
macOS limits a socket path to 104 bytes, and a path under the home directory
can exceed that, so the location is short and fixed. A runtime refuses to
start unless the directory is a real directory, owned by you, with mode 700.

Then start:

```sh
WATT_CODE_TARGET_DSH="$HOME/.cache/watt-code/dsh" bash scripts/deploy.sh
```

Open the URL it prints. Stop DSH and every runtime it created with:

```sh
python3 scripts/stop.py
```

Watt Code keeps its DSH home in `~/.cache/watt-code/dsh-home/<checkout directory name>`.
It refuses to install into `~/.dsh`, so an existing DSH setup is not touched.

That home has one profile, `watt-code`, with one preset, "Watt Code single-entry
agent". DSH's own presets (standard, ptc, minimal, cordis) are turned off in it,
so every session there is a Watt Code session.

Do not add a preset without the Watt Code plugin to this profile. The plugins do
not check which preset a session uses; they rely on the profile holding only
Watt Code presets. A session of any other preset is a plain DSH session with no
`execute_code` and no runtime, yet the page still shows it the runtime selector
and the other Watt Code controls, which do nothing for it, and sending may stay
locked because no runtime is selected. Watt Code sessions are not affected. To
use DSH's own presets, run DSH with your own home. A preset from another plugin
works here as long as it carries the Watt Code plugin.

For the same reason, do not point this profile at a home that already has
sessions made with DSH's own presets: with those presets turned off, such
sessions no longer open.

## Supported DSH version

The plugins are verified against one DSH commit, recorded in
`scripts/target-dsh-version` (tag `dsh-v0.2.2-rc.5`). `deploy.sh` refuses any
other commit. Later DSH versions still load the plugins, but DSH's system prompt
has changed since and the context savings are smaller there. To start on
another version anyway, set `WATT_CODE_ANY_DSH=1`.

## The semantic service (optional)

It is a separate process with its own model settings. Without it everything
else works; the agent has no `svc.semantic`.

Create `~/.watt-code/semantic/config.toml` (mode 600):

```toml
base_url = "https://api.deepseek.com/beta"
model = "deepseek-flash"
api_key = "sk-..."
context_window = 1000000
```

Start it from `packages/semantic-service` with `python -m semantic_service`, in
a Python environment built from that directory's `requirements.lock`. It
listens on 127.0.0.1 and prints its address. Add that address as a service
named `semantic` in the Watt Code runtime panel's Services tab.

## Development

Python code uses the standard library only; the TypeScript toolchain (`tsc`,
`oxlint`, `tsx`) comes from the DSH checkout, so there is nothing to install
in this repository.

```sh
export WATT_CODE_TARGET_DSH="$HOME/.cache/watt-code/dsh"
python3 scripts/build.py                        # plugin build, into packages/dsh-plugin/dist/
python3 scripts/test.py                         # conventions, tsc --noEmit, unit tests
python3 scripts/test.py --tag target-dsh        # plus integration tests against the DSH checkout
ruff check --config packages/runtime/pyproject.toml .
ruff format --check --config packages/runtime/pyproject.toml .
python3 scripts/lint_ts.py
```

Some tests start a Python 3.14 of their own and look for Homebrew's
(`/opt/homebrew/opt/python@3.14/bin/python3.14`); set `WATT_CODE_TEST_PYTHON` to
use another one.

See `docs/test-writing.md` for tests that involve processes, sockets and
asynchronous events, `docs/methodology.md` for why the code is written the way
it is, and `docs/invariants.md` for the rules no change may break. The
sketches in `tests/acceptance/sketches/` hold the model-facing texts that
tests compare the code against.

## License

MIT. See `LICENSE`. Third-party code and dependencies are listed in
`THIRD_PARTY_NOTICES.md`.
