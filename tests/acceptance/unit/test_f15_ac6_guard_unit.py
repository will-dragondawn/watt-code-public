"""AC-6 unit: the global host refuses the old DSH home and its default fallback."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
HELPER = Path(__file__).resolve().parent / "helpers" / "f15_unit.mjs"
PLUGIN = ROOT / "packages" / "dsh-plugin"
OLD_HOME = os.path.expanduser("~/.dsh")


def run_scenario(name: str, old_home: str) -> dict:
    completed = subprocess.run(
        ["node", str(HELPER), name],
        env={**os.environ, "F15_PLUGIN_ROOT": str(PLUGIN), "F15_OLD_HOME": old_home},
        capture_output=True,
        text=True,
        timeout=60,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"f15 unit helper {name} failed:\n{completed.stdout}\n{completed.stderr}"
        )
    return json.loads(completed.stdout.strip().splitlines()[-1])


@unittest.skipUnless(
    (PLUGIN / "dist" / "host.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
@unittest.skipUnless(os.path.isdir(OLD_HOME), f"old DSH home {OLD_HOME} is missing")
class F15Ac6GuardUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run_scenario("hostGuard", OLD_HOME)

    def test_refuses_the_old_home_and_the_default_fallback(self):
        self.assertIn("refusing to load", self.result["oldHome"])
        self.assertIn("refusing to load", self.result["unset"])


if __name__ == "__main__":
    sys.exit(unittest.main())
