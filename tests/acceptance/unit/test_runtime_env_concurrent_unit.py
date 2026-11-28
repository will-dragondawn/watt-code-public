"""runtime_env.py: two processes that find no environment build it once.

Test files run in parallel, and on a machine with an empty cache several of
them ask for the same environment at once. Without the lock the second
``uv venv --clear`` wipes the environment the first is installing into.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "runtime_env.py"

# `venv` takes long enough for the second process to arrive while it runs.
FAKE_UV = """#!/bin/bash
echo "$1" >> "$FAKE_UV_LOG"
if [ "$1" = venv ]; then
  sleep 1
  mkdir -p "${@: -1}/bin" && cp "$5" "${@: -1}/bin/python"
fi
"""


class RuntimeEnvConcurrent(unittest.TestCase):
    def test_two_processes_build_the_environment_once(self):
        tmp = Path(tempfile.mkdtemp(prefix="runtime-env-"))
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / "bin").mkdir()
        uv = tmp / "bin" / "uv"
        uv.write_text(FAKE_UV)
        uv.chmod(0o755)
        base = tmp / "base-python"
        base.write_text("#!/bin/bash\n")
        base.chmod(0o755)
        log = tmp / "uv.log"
        env = {
            **os.environ,
            "HOME": str(tmp / "home"),
            "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}",
            "FAKE_UV_LOG": str(log),
        }
        running = [
            subprocess.Popen(
                [sys.executable, str(SCRIPT), str(base)],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(2)
        ]
        results = [(process.communicate(timeout=30), process.returncode) for process in running]  # fmt: skip
        for (_, stderr), code in results:
            self.assertEqual(code, 0, stderr)
        first, second = (stdout.strip() for (stdout, _), _ in results)
        self.assertEqual(first, second)
        self.assertTrue(Path(first).is_file(), first)
        self.assertEqual(sorted(log.read_text().split()), ["pip", "venv"])


if __name__ == "__main__":
    unittest.main()
