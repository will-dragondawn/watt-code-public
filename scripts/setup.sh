#!/bin/bash
# One-time setup: fetch the DSH version this checkout is pinned to
# (scripts/target-dsh-version), build it and create the watt-code profile.
# The checkout goes to WATT_CODE_TARGET_DSH, or ~/.cache/watt-code/dsh.
# Running it again is safe: an existing checkout and profile are kept.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(<"$ROOT/scripts/target-dsh-version")"
TARGET="${WATT_CODE_TARGET_DSH:-$HOME/.cache/watt-code/dsh}"

for tool in git node pnpm uv python3; do
  if ! command -v "$tool" >/dev/null; then
    echo "setup.sh: $tool is required" >&2
    exit 2
  fi
done

if [ ! -d "$TARGET/.git" ]; then
  git clone https://github.com/deepseek-ai/deepseek-harness.git "$TARGET"
fi
if [ "$(git -C "$TARGET" rev-parse HEAD)" != "$VERSION" ]; then
  git -C "$TARGET" fetch origin
  git -C "$TARGET" checkout --detach "$VERSION"
fi

cd "$TARGET"
pnpm install --frozen-lockfile
pnpm run build

# --from-default-profile replaces a profile of the same name, so it runs only
# when there is none.
export DSH_HOME="$TARGET/.dsh-home"
if [ ! -d "$DSH_HOME/profiles/watt-code" ]; then
  grep -qxF '.dsh-home/' .git/info/exclude || printf '.dsh-home/\n' >> .git/info/exclude
  node --import tsx/esm apps/cli/src/bin.ts --profile watt-code --from-default-profile web --dump-default-config >/dev/null
fi

CREDENTIALS="$DSH_HOME/.credentials.yaml"
echo "setup.sh: DSH $VERSION is ready at $TARGET"
if [ ! -f "$CREDENTIALS" ]; then
  echo "setup.sh: put your DeepSeek API key in $CREDENTIALS (mode 0600):"
  echo "    version: 1"
  echo "    refs:"
  echo "      DEEPSEEK_API_KEY: <your key>"
fi
if [ ! -d /opt/wc ]; then
  echo "setup.sh: create the socket directory once (it needs sudo, so this script does not):"
  echo '    sudo mkdir -m 700 /opt/wc && sudo chown "$USER" /opt/wc'
fi
echo "setup.sh: then start with:"
echo "    WATT_CODE_TARGET_DSH=\"$TARGET\" bash scripts/deploy.sh"
