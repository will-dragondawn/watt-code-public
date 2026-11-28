#!/bin/bash
# Build this checkout and start the target DSH with the watt-code profile.
# WATT_CODE_TARGET_DSH is required; every path is derived from this script.
# The DSH home defaults to ~/.cache/watt-code/dsh-home/<worktree directory name>
# (the seat name), so `bash scripts/deploy.sh` and `python3 scripts/stop.py`
# need no arguments. WATT_CODE_DSH_HOME overrides it; stop.py then needs the
# same value. The home is stable, so repeated runs reuse the same sessions,
# registry and runtimes instead of leaving a trail of temporary homes.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET="${WATT_CODE_TARGET_DSH:-}"

if [ -z "$TARGET" ]; then
  echo "deploy.sh: set WATT_CODE_TARGET_DSH to the target DSH checkout" >&2
  exit 2
fi
if [ ! -f "$TARGET/apps/cli/src/bin.ts" ]; then
  echo "deploy.sh: WATT_CODE_TARGET_DSH=$TARGET is not a DSH checkout" >&2
  exit 2
fi
# The plugins are verified against one DSH commit; another one may load and
# still behave differently (its system prompt, for one).
if [ "${WATT_CODE_ANY_DSH:-0}" != "1" ]; then
  DSH_VERSION="$(<"$ROOT/scripts/target-dsh-version")"
  ACTUAL_DSH="$(git -C "$TARGET" rev-parse HEAD 2>/dev/null || echo "no git commit")"
  if [ "$ACTUAL_DSH" != "$DSH_VERSION" ]; then
    echo "deploy.sh: $TARGET is at $ACTUAL_DSH, expected $DSH_VERSION; run scripts/setup.sh, or set WATT_CODE_ANY_DSH=1 to start anyway" >&2
    exit 2
  fi
fi
if [ ! -d "$TARGET/.dsh-home/profiles/watt-code" ]; then
  echo "deploy.sh: $TARGET/.dsh-home/profiles/watt-code is missing; run scripts/setup.sh" >&2
  exit 2
fi

# The runtime's dedicated Python: one pinned patch version, installed by uv
# outside PATH. These variables stay local to deploy; nothing here is exported
# to DSH, the runtime or sh.
PYTHON_VERSION="$(<"$ROOT/scripts/runtime-python-version")"
PYTHON_ROOT="$HOME/.cache/watt-code/python"
UV_CACHE="$HOME/.cache/watt-code/uv-cache"
if ! command -v uv >/dev/null; then
  echo "deploy.sh: uv is required to install the runtime Python" >&2
  exit 2
fi
if ! UV_CACHE_DIR="$UV_CACHE" uv python install --install-dir "$PYTHON_ROOT" --no-bin "$PYTHON_VERSION"; then
  echo "deploy.sh: cannot install Python $PYTHON_VERSION into $PYTHON_ROOT" >&2
  exit 2
fi
if ! PYTHON="$(UV_CACHE_DIR="$UV_CACHE" UV_PYTHON_INSTALL_DIR="$PYTHON_ROOT" uv python find --managed-python --no-project --system "$PYTHON_VERSION")"; then
  echo "deploy.sh: cannot find Python $PYTHON_VERSION in $PYTHON_ROOT" >&2
  exit 2
fi
if ! REAL_PYTHON="$(realpath "$PYTHON")" || ! REAL_ROOT="$(realpath "$PYTHON_ROOT")"; then
  echo "deploy.sh: cannot resolve $PYTHON inside $PYTHON_ROOT" >&2
  exit 2
fi
case "$REAL_PYTHON" in
  "$REAL_ROOT"/*) ;;
  *)
    echo "deploy.sh: $PYTHON resolves to $REAL_PYTHON, outside $REAL_ROOT" >&2
    exit 2
    ;;
esac
ACTUAL_VERSION="$("$PYTHON" -I -c 'import platform; print(platform.python_version())')"
if [ "$ACTUAL_VERSION" != "$PYTHON_VERSION" ]; then
  echo "deploy.sh: $PYTHON is Python $ACTUAL_VERSION, expected $PYTHON_VERSION" >&2
  exit 2
fi
# The runtime's packages (pydantic, the MCP SDK, the code generator) come from
# the lock file, in a venv on that Python; config.python points at the venv.
if ! PYTHON="$(python3 "$ROOT/scripts/runtime_env.py" "$PYTHON")"; then
  echo "deploy.sh: cannot build the runtime environment from packages/runtime/requirements.lock" >&2
  exit 2
fi
echo "deploy.sh: runtime Python $PYTHON_VERSION at $PYTHON"

WC_DSH_HOME="${WATT_CODE_DSH_HOME:-$HOME/.cache/watt-code/dsh-home/$(basename "$ROOT")}"
PIDFILE="$WC_DSH_HOME/dsh.pid"

if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
  echo "deploy.sh: already running (pid $(cat "$PIDFILE")); stop it first" >&2
  exit 1
fi
rm -f "$PIDFILE"

echo "deploy.sh: building $ROOT against $TARGET"
(cd "$ROOT" && WATT_CODE_TARGET_DSH="$TARGET" python3 scripts/build.py)

# First run seeds the stable home from the target DSH; later runs keep sessions,
# the runtime registry and live runtimes.
if [ ! -d "$WC_DSH_HOME/profiles/watt-code" ]; then
  mkdir -p "$WC_DSH_HOME"
  cp -R "$TARGET/.dsh-home/." "$WC_DSH_HOME/"
fi

PATCH="$ROOT/packages/dsh-plugin/preset.patch.yml"
DEST="$WC_DSH_HOME/profiles/watt-code/cordis.patch.yml"
ROOT="$ROOT" PYTHON="$PYTHON" OLD_HOME="$HOME/.dsh" python3 - "$PATCH" "$DEST" <<'PY'
import os
import re
import sys

source, dest = sys.argv[1], sys.argv[2]
text = open(source, encoding="utf-8").read()
root = os.environ["ROOT"]
text = re.sub(r"name: '[^']*?(/packages/[^']*)'", lambda m: f"name: '{root}{m.group(1)}'", text)
text = re.sub(r"(?m)^(\s*python:\s*).*$", lambda m: m.group(1) + os.environ["PYTHON"], text)
text = re.sub(r"(?m)^(\s*oldHome:\s*).*$", lambda m: m.group(1) + os.environ["OLD_HOME"], text)
with open(dest, "w", encoding="utf-8") as handle:
    handle.write(text)
PY

# A home's own overlay (the daily environment's slots) rides on every start;
# deploy.sh never writes it. Launcher flags (--profile, --patch) come before the
# web app's flags: the launcher stops parsing at the first flag it does not own.
LAUNCH_ARGS=(--profile watt-code)
LOCAL_PATCH="$WC_DSH_HOME/profiles/watt-code/local.patch.yml"
if [ -f "$LOCAL_PATCH" ]; then
  LAUNCH_ARGS+=(--patch "$LOCAL_PATCH")
  echo "deploy.sh: local overlay $LOCAL_PATCH"
fi
# Fixed-port callers let DSH bind directly: a second socket can misread TIME_WAIT,
# and a preflight cannot reserve the port. Other callers retain the fallback for
# an inherited WATT_CODE_PORT that another instance holds.
PORT="${WATT_CODE_PORT:-0}"
if [ "${WATT_CODE_PORT_STRICT:-0}" != "1" ]; then
  PORT="$("$PYTHON" -I - "$PORT" <<'PY'
import socket
import sys

wanted = int(sys.argv[1])


def free(port: int) -> bool:
    probe = socket.socket()
    try:
        probe.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        probe.close()


if wanted == 0 or free(wanted):
    print(wanted)
    raise SystemExit(0)
print(f"deploy.sh: port {wanted} (WATT_CODE_PORT) is in use; letting the system choose one", file=sys.stderr)
print(0)
PY
  )"
fi
if [ -z "$PORT" ]; then
  echo "deploy.sh: cannot choose a web port" >&2
  exit 2
fi
LAUNCH_ARGS+=(--host 127.0.0.1 --port "$PORT" --no-open)

if [ "$PORT" = "0" ]; then
  echo "deploy.sh: web port chosen by the system"
else
  echo "deploy.sh: web port $PORT"
fi
echo "deploy.sh: DSH_HOME=$WC_DSH_HOME"
if [ -n "${WATT_CODE_DSH_HOME:-}" ]; then
  echo "deploy.sh: stop with: WATT_CODE_DSH_HOME=\"$WC_DSH_HOME\" python3 scripts/stop.py"
else
  echo "deploy.sh: stop with: python3 scripts/stop.py"
fi
echo "deploy.sh: open the URL printed below; Ctrl-C asks in that terminal whether to stop this home's runtimes"
cd "$TARGET"
# Ctrl-C reaches this wrapper and DSH together. The wrapper stays out of the way
# (it ignores SIGINT): DSH's own shutdown runs the plugin's disposal, and only
# that process can ask the person and record the answer in the registry - a
# wrapper has no way to stop a runtime as a deliberate act.
# A background job of a script gets /dev/null as stdin; the plugin's shutdown
# question needs the person's terminal, so hand it over when one can be opened.
# `-r /dev/tty` is not the test: the device node exists even when this process
# has no controlling terminal, and the redirection then fails to open.
if { : < /dev/tty; } 2>/dev/null; then
  env DSH_HOME="$WC_DSH_HOME" node --import tsx/esm apps/cli/src/bin.ts "${LAUNCH_ARGS[@]}" < /dev/tty &
else
  echo "deploy.sh: no terminal to ask on; runtimes are kept when this instance stops"
  env DSH_HOME="$WC_DSH_HOME" node --import tsx/esm apps/cli/src/bin.ts "${LAUNCH_ARGS[@]}" < /dev/null &
fi
CHILD=$!
echo "$CHILD" > "$PIDFILE"

stop_child() {
  kill "$CHILD" 2>/dev/null || true
  wait "$CHILD" 2>/dev/null || true
  rm -f "$PIDFILE"
}

# SIGINT is the person's interrupt and belongs to DSH's graceful path (it may be
# asking a question); this wrapper only waits and cleans up. SIGTERM is a
# supervisor's stop, and the cleanup is the same.
trap '' INT
trap stop_child TERM
trap 'stop_child' EXIT
wait "$CHILD"
