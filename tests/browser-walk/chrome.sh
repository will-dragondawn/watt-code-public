#!/bin/bash
# Start the Chrome that exploring scripts attach to. Runs in the foreground
# until killed, so start it with sh_bg. One per worktree.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PROFILE="$ROOT/.browser-walk/chrome-profile"
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

if [ -f "$PROFILE/DevToolsActivePort" ]; then
  PORT="$(sed -n 1p "$PROFILE/DevToolsActivePort")"
  WS_PATH="$(sed -n 2p "$PROFILE/DevToolsActivePort")"
  # Still ours only if the browser on that port has the WebSocket path this profile recorded:
  # after a crash, another Chrome may have taken the port.
  VERSION="$(curl -s --max-time 2 "http://127.0.0.1:$PORT/json/version" || true)"
  if [ -n "$WS_PATH" ] && grep -qF "$WS_PATH\"" <<<"$VERSION"; then
    echo "A Chrome is already open for this worktree."
    exit 1
  fi
fi
if [ ! -x "$CHROME" ]; then
  echo "Chrome is not installed at $CHROME."
  exit 1
fi

rm -rf "$PROFILE"
mkdir -p "$PROFILE"
exec "$CHROME" --headless=new --remote-debugging-port=0 --user-data-dir="$PROFILE" \
  --no-first-run --no-default-browser-check about:blank
