"""F3 AC-5 target-DSH: DSH's packaged rg is on the runtime PATH, with --no-config.

The scenario removes any system rg from the launch PATH and points
RIPGREP_CONFIG_PATH at a config with an invalid flag, so the run only passes
through the plugin's wrapper around DSH's own rg.
"""

import json
import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F3Ac5RgTargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f15_env.run_scenario("f3-rg")
        tool = cls.r["tool"]
        cls.report = json.loads(tool[tool.index("{") :])

    def test_rg_runs_from_the_plugin_bin_and_wraps_dshs_rg(self):
        self.assertEqual(self.report["version"], 0)
        self.assertEqual(self.report["which"], f"{self.r['toolBin']}/rg")
        rg = self.r["rg"]
        self.assertEqual(
            self.report["script"], f"#!/bin/sh\nexec '{rg}' --no-config \"$@\"\n"
        )

    def test_a_quoted_pattern_is_found_and_config_is_ignored(self):
        self.assertEqual(self.report["foundRc"], 0)
        self.assertEqual(
            self.report["found"], "./needle.txt:1:a $x 'q' \"d\" back\\slash\n"
        )
        self.assertTrue(self.report["args"].startswith("rg -n -F "))


if __name__ == "__main__":
    unittest.main()
