"""dogfood-environment AC-4 (R5): deploy.sh starts DSH with the home's local overlay.

deploy.sh runs for real against the target checkout (Python step, plugin build),
with a ``node`` shim first on PATH: the shim records the DSH launch argv and exits
instead of booting, and passes every other node call (tsc) to the real node. The
home is pre-created, so deploy.sh never seeds it from the target's .dsh-home.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SERIAL_REASON = (
    "runs deploy.sh, which rebuilds packages/dsh-plugin/dist in this checkout; "
    "serial keeps two builds from writing the same files"
)
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402

DEPLOY = f15_env.ROOT / "scripts" / "deploy.sh"
REAL_NODE = shutil.which("node")
TARGET = f15_env.target_root()
SEED_PROFILE = TARGET / ".dsh-home" / "profiles" / "watt-code" if TARGET else None

NODE_SHIM = """#!/bin/bash
for arg in "$@"; do
  if [ "$arg" = apps/cli/src/bin.ts ]; then
    printf '%s\\n' "$@" > "$NODE_ARGV_LOG"
    exit 0
  fi
done
exec "$REAL_NODE" "$@"
"""

OVERLAY = b"""- id: preset-watt-code
  config:
    id: watt-code
    plugins: []
"""


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
@unittest.skipUnless(REAL_NODE, "node is not on PATH")
@unittest.skipUnless(
    SEED_PROFILE and SEED_PROFILE.is_dir(),
    "the target checkout has no .dsh-home/profiles/watt-code, which deploy.sh requires",
)
class DogfoodAc4LocalPatch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dogfood-ac4-"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home = self.tmp / "dsh-home"
        self.profile = self.home / "profiles" / "watt-code"
        self.profile.mkdir(parents=True)
        shim = self.tmp / "bin" / "node"
        shim.parent.mkdir()
        shim.write_text(NODE_SHIM)
        shim.chmod(0o755)
        self.argv_log = self.tmp / "argv"
        self.env = {
            **os.environ,
            "PATH": f"{shim.parent}:{os.environ['PATH']}",
            "REAL_NODE": REAL_NODE,
            "NODE_ARGV_LOG": str(self.argv_log),
            "WATT_CODE_DSH_HOME": str(self.home),
            # deploy.sh's build runs tsc, whose compile cache would land in TMPDIR.
            "NODE_DISABLE_COMPILE_CACHE": "1",
        }

    def deploy(self) -> list[str]:
        completed = subprocess.run(
            ["/bin/bash", str(DEPLOY)],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=600,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr[-2000:])
        self.assertFalse((self.home / "dsh.pid").exists())
        return self.argv_log.read_text().splitlines()

    def test_the_local_overlay_rides_on_the_launch_and_is_never_written(self):
        overlay = self.profile / "local.patch.yml"
        overlay.write_bytes(OVERLAY)
        argv = self.deploy()
        # Launcher flags first: DSH stops parsing its own flags at --host.
        start = argv.index("--profile")
        self.assertEqual(
            argv[start : start + 4], ["--profile", "watt-code", "--patch", str(overlay)]
        )
        self.assertEqual(argv.count("--patch"), 1)
        self.assertEqual(overlay.read_bytes(), OVERLAY)

    def test_without_a_local_overlay_there_is_no_patch_argument(self):
        argv = self.deploy()
        self.assertIn("--profile", argv)
        self.assertNotIn("--patch", argv)
        self.assertFalse((self.profile / "local.patch.yml").exists())


if __name__ == "__main__":
    unittest.main()
