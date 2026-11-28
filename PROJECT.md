# Watt Code — project instructions

> This file is project-owned and is injected into every session; you never need to read
> it back. It holds what is true of this project only. How each seat works (picking up
> a ticket, tests, code review, acceptance, merging) is in the seat's role. Detail
> belongs in `docs/`, or in the services' instructions. No plugin and no agent may
> rewrite this file without the owner's explicit approval.
>
> "ticket" and "feature" are the same thing: the panel says ticket; the `feature_*`
> tools, `metadata.feature` and `/features/…` paths say feature.

## What this project is

watt-code is a set of DeepSeek Harness (DSH) plugins that bring Watt's context
techniques to DSH's coding agent: a persistent Python command center, a single exit to
the model (`show_to_llm`), frequent tools always present and rare ones discovered on
demand, context swap-out without summarizing, a reading service, and layered views of
code for the model.

It is also an experiment: on the same problems and the same model, compare DSH's native
mode, DSH's own ptc mode, and ptc with these plugins, to see whether a smaller and
slower-growing context keeps or improves quality. Goals and metrics: `docs/vision.md`.

## Project rules

- **Nothing without a reason.** Whatever cannot name its reason is deleted by default.
  No code without a caller, no empty shells, no `NotImplementedError` placeholders.
  Exceptions: what real use has triggered, and what security or an invariant needs.
  Details: `docs/methodology.md`.
- **One-way doors are designed carefully; two-way doors get the smallest
  implementation.** One-way doors here: protocols and data formats, anything stored in
  the DSH session format, identifier schemes, security boundaries. Careful design
  usually means a version number and "unknown values are rejected", not code written
  ahead.
- **Sketch first.** Every ticket's spec carries a sketch: the data, the call path, and
  what is deliberately not done. The implementation does not change the sketch's
  signatures.
- **Invariants** are in `docs/invariants.md`, each with a rejection test; no change may
  violate one. A ticket that needs to change one says so in its spec and the owner
  decides.
- **Deferred designs** are in `docs/deferred-designs.md`, each with a trigger. Until
  the trigger occurs they are not built, and no interface is reserved for them.
- **Plugins only; DSH itself is not modified.** DSH's source is a read-only reference
  at `../deepseek-harness-latest` (pinned; not updated automatically). If a change to
  DSH or a fork of its agent loop seems necessary, stop and ask the owner.
- **Never install this project's plugins into the old DSH home (`~/.dsh`).** That is
  invariant 4. A passing unit test does not prove a plugin loads in the target DSH;
  when a criterion needs a live check, run it there or say exactly what is unverified.
- **Interfaces for the model follow conventions it already knows:** the Python standard
  library and POSIX (`subprocess.CompletedProcess` fields, `pathlib`, built-in
  exceptions, `help()` and docstrings, `str_replace`-style edits). Borrow a name only
  with its meaning; design your own only where no convention exists.
- **Names** follow the domain (runtime, command center, dsh-plugin), never roadmap
  numbers. Only acceptance test files and test names carry the ticket and the criterion
  number.
- **Terms.** *runtime*: one separately managed, persistent unit: a Python process of
  this project's pinned version, the subprocesses it starts, and the code directory it
  is bound to. *command center*: the layer inside a runtime where the agent's
  orchestration code and this project's SDK functions run and variables persist. Not
  "kernel", "interpreter" or "executor". Project or business code does not run in the
  command center; tools there run it as subprocesses in its own environment.
  *sandbox* (沙箱): an environment isolated by default, such as E2B. DSH's `sandbox`
  setting is only a process's write-permission rule; call it 写权限规则.
- **Language.** What the owner reads (messages, reports, specs, acceptance criteria,
  task files) is in Chinese, with terms kept in English. Code, comments, commit
  messages and model-facing text are in English.
- **Old code** (Watt v2 `../watt-monorepo`, v3 `../watt-monorepo-v3`) is consulted on
  demand; old behaviour is not a requirement. When porting: move it as it is, get it
  working in the target as a baseline, then prune with evidence. No aimless full scans.
- **Write only in your own worktree.** Never run a git command in the directory above
  the repository.
- **This repository is public.** Whatever is committed (docs, specs, sketches, tests,
  fixtures, commit messages) names no absolute path on anyone's machine, no host name,
  IP address, account name or SSH alias, and no credential (examples use placeholders).
  Things outside the repository are named, or given as a path relative to it. Projects
  that are not released may be named; their internals (databases, storage, servers) are
  not described.

## Tests

- One entry: `python3 scripts/test.py`. By default it runs the unit files only.
  Integration files run only with `--tag <tag>` (`target-dsh`, `live-llm`, `panda`,
  `relay-slow`); add `--skip-unit` to run just those. `--list-files` prints the
  selection without running.
- **Slow tests** are the `relay-slow` tag (one scenario waits 310 seconds). They are
  not part of "the full suite"; the entry accepts the tag only with
  `WATT_CODE_RUN_RELAY_SLOW=1`. Run them only when the owner names them.
- Every test file declares `PARALLEL = True`, or `SERIAL_REASON = "<why>"`. New files
  are parallel unless they truly cannot be. Each file gets its own empty `TMPDIR` and
  fails if it leaves anything there. `scripts/check_test_conventions.py` enforces the
  layout and runs first.
- Evaluation (SWE-bench and the library problems) is a separate layer under `bench/`,
  not part of the tests. The product does not know the bench exists. Rules for running
  and judging: `bench/README.md`.

## Verification runs

Starting a target DSH instance to verify something:

- The Dev Lead, Sub Dev, Reviewer and Dev Ninja may start one; the Architect and the
  Principal do not.
- Start it from your own worktree with `bash scripts/deploy.sh` and no arguments. The
  home defaults to `$HOME/.cache/watt-code/dsh-home/<worktree directory name>`, so the
  directory name says whose instance it is; the port is assigned by the system. One
  home runs one instance; `deploy.sh` refuses a second.
- Stop it as soon as you are done: `python3 scripts/stop.py`. It stops DSH and then
  every runtime that instance created (runtimes are separate processes and outlive
  DSH). If it returns 1, deal with what it lists and report it.
- Inside a Watt Code session the shell inherits the session's own
  `WATT_CODE_DSH_HOME` and `WATT_CODE_PORT`. Start and stop your instance with
  `env -u WATT_CODE_DSH_HOME -u WATT_CODE_PORT …`, or you will hit the instance you are
  running in.
- A session that starts an instance or opens a browser must be in **Full access**.
  Under Workspace Write `deploy.sh` cannot write its home and Chrome cannot start. If
  you see those errors, stop and ask the owner to switch; do not work around them.
- An instance a seat starts runs with the target DSH's sandbox set to
  `danger-full-access`: the seat's own write-permission rule is the boundary, and macOS
  does not allow one isolation inside another.

## Browser walks and the manual checklist

- The tool is `tests/browser-walk/` (Playwright on the installed Chrome); how to use
  it, with examples to copy: `docs/browser-walk.md`. While working, keep a Chrome open
  and attach small scripts to it; for delivery, write the flow as one walk and run it.
- A run leaves its video, trace and screenshots in `.browser-walk/` (not in git), and
  the next run clears them. After the delivery walk, copy them to
  `.browser-walk/kept/<ticket key>/`, which runs do not clear. Recordings stay on this
  machine; they are not uploaded.
- The manual checklist is `docs/features/<ticket key>/manual-e2e.md`. Its first lines
  give the absolute path of the kept recording and the commit it shows.

## Merging

- `main` is checked out in the main worktree (the first line of `git worktree list`).
  Confirm it is clean, then
  `git merge --squash <branch>` there and commit.
- The commit message names the ticket key (or one sentence for a small job), the
  lean-task task ids, and the accepted commit. Do not push unless the owner asks.
- The ticket's docs branch (`docs/<key>`) is not merged on its own: the feature branch
  starts from its final commit, so docs and implementation are one squash commit.

## Where to look

- Goals, hypotheses, metrics, key decisions: `docs/vision.md`
- Why the code is written this way: `docs/methodology.md`
- Invariants: `docs/invariants.md`; deferred designs: `docs/deferred-designs.md`
- How the plugins attach to DSH: `docs/dsh-integration.md`; starting and stopping the
  target DSH: `README.md` (Quick start)
- Each ticket's spec, sketch and acceptance criteria: `docs/features/<key>/`
- DSH source (read-only): `../deepseek-harness-latest`; its architecture overview is
  `docs/architecture.md` there

## Task system

This project is tracked in **lean-task**; task content lives in its files, not in git.

- Project key `watt-code`.
- At the start of a session: read the bound task's `/plan.md`, then the project
  `/roadmap.md` and, if the task has `metadata.feature`, `/features/<key>/roadmap.md`.
  Reply in three to five lines: done, next, open questions, what you will do.
- Machine-readable facts (commit, environment, reproduction) go in metadata, not prose.

## End-of-turn check

- Did you update the bound task (`status`, `/plan.md`) if you changed things?
- Is the next action explicit, with a name on it if someone else must decide?
