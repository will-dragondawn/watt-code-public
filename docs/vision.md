# Vision and experiment design

[中文](vision.zh.md)

## Why
Squeeze the main agent's context window clean, and get an agent that is
smarter, cheaper and holds a longer task horizon. One person cannot win on
breadth; context efficiency is a narrow cut where one can.

The goal is not to "prove we are right" but to **find out whether we are**.

## Hypotheses and metrics
1. The main agent's **running context** grows more slowly, peaks lower and ends smaller.
   - **Main metric**: the main agent's context size, recorded once per cycle:
     growth slope, peak, final size. Not total tokens.
2. Given that, quality is the same or better. → % Resolved on SWE-bench Lite.
   **This is the core claim.**
3. Speed and total cost may go either way (a single call is faster, but
   progressive disclosure takes more rounds; reading by a sub-agent raises total
   tokens). → Wall time, number of LLM calls, total tokens, cost: recorded only,
   not optimized.

Supporting evidence (to be checked against our own data): Chroma's Context Rot
study (2025-07, 18 models) found that longer input makes models less reliable,
even on simple tasks.

## Evaluation: SWE-bench Lite
- A public leaderboard; results can be submitted (following the
  SWE-bench/experiments repository).
- **Development set**: twenty to thirty tasks with light environments and fast
  tests; daily iteration runs only these. **Held-out set**: the rest, never used
  for tuning, run as a whole batch at stage boundaries.
- **Solving and judging happen in different environments.** Solving (daily
  development) is local: `git checkout` of the task's commit plus one uv venv
  per task, with dependencies installed as each task's official SWE-bench 5.x
  Dockerfile / eval.sh does (the 4.x install table is out of date); this
  project's tools load straight from the repository and enter no image. Judging
  uses only the final patch, handed to the official judging tool (Docker on a
  judging machine, or sb-cli in the cloud), in batches. The development set also
  requires "installs on this machine" (old Pythons and old dependencies often do
  not install on Apple Silicon). Passing locally is not passing the judge; only
  the official tool's score counts.
- Controls: DSH's native mode, and DSH's own ptc mode (TypeScript; optionally
  persistent, which matches this project on the "persistent state" variable).
  This project: native mode plus the plugins (our own Python execution tool).
  Same harness, same model, only the plugins switch; comparisons note that the
  controls write TypeScript and this project writes Python. Claude Code is an
  outside reference.

## Key decisions
- **DSH plugins; no harness of our own, no replaced agent loop.** The outer
  loop, sessions, permissions, sub-agents, UI and headless runs are DSH's; we
  build only the context-related plugins.
- **The command center is separate from the task's code.** The command center
  uses this project's pinned Python version, and its daily work is reading and
  writing code as text. To run the task's code or tests, tools in the command
  center start subprocesses in the task's own venv, and the results come back
  into command-center variables. The command center is not put inside the task's
  environment, so its abilities do not break with the task's Python version.
- **Local first, no E2B sandbox.** The exception is SWE-bench task containers.
  The sandbox design is on file (`deferred-designs.md`).
- Frequent tools stay in the system prompt (never swapped out, cache-friendly);
  rare ones are discovered progressively; recorded call frequencies adjust which
  is which.

## Stages
0. **Probe (half a day)**: a minimal persistent Python command center as a DSH
   `ptc-runtime` provider; confirm that a compaction plugin / surface replacement
   can carry "swap out without summarizing"; whether `agent/turn-stopping` can
   veto an ending; one SWE-bench Lite task run headless through the DSH Python SDK.
   - **Done (2026-11-16)**: the built-in PTC accepts only TypeScript → Python
     execution goes through our own tool in native mode; swap-out can hang on
     `compaction/prune` plus surface `replace`; `agent/turn-stopping` cannot
     veto, and `agent.steer` can continue a step. The headless SWE-bench run was
     split off and not done in this stage.
1. **Tracer bullet and bench**: first rebuild, within this project's frame, the
   foundations of a coding agent: reading, writing and editing files, searching,
   running commands and tests in the task's environment (tools in the command
   center, run as subprocesses); whatever cannot be built shows here. Then get
   the development set running, record the metrics and compare with the two controls.
2. **Watt's core context techniques**: tools always present plus progressive
   discovery; swap-out (cycles, two swapped-out blocks, triggered at 60% and
   pressed back to 20%, a tool to recover history); long tasks and the "plant a
   constraint early" test.
3. **Reading and presentation**: a reading sub-agent; code views (on ast-outline
   or Reveal, adding multi-level folding inside function bodies, expanding
   selections, block moves and edit guards).
4. **Kernel² (kernel square; not the first priority, after the foundations)**:
   drive the runtime of the task's environment from the command center, to get
   what reading code cannot give. Two levels:
   - **Probing runs**: the agent writes a few lines of Python (import a module,
     look at an object's real type and source, call a function with some input);
     a tool runs them as a one-off subprocess in the task's venv and the result
     returns to a command-center variable. The same mechanism as running tests:
     not persistent, no objects passed between processes.
   - **A stateful debug tool**: start the task's code as a subprocess in debug
     mode, keep it alive and stopped at a breakpoint, look at variables and the
     real runtime implementation on the agent's instructions (`inspect` runs in
     the debugged process), and end it when done. Built on debugpy and DAP.
