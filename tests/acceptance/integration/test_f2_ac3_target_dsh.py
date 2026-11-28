"""F2 AC-3 target-DSH: the runtime environment is DSH's scrubbedParentEnv(); sh is non-interactive.

Launch variables reach the runtime unless their names contain
KEY/PASSWORD/SECRET/TOKEN (any case) or start with DSH_; a key held only in the
DSH credential store never appears; the plugin's tool directory is put first
on PATH and nothing else changes (invariant 2, F3). Only fake markers are used.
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
class F2Ac3EnvTargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        result = f15_env.run_scenario("f2-ac3-env")
        tool = result["tool"]
        cls.report = json.loads(tool[tool.index("{") :])
        cls.result = result

    def test_plain_launch_variables_reach_the_runtime(self):
        self.assertEqual(self.report["markers"]["F2_PLAIN_MARKER"], "f2-plain")

    def test_sensitive_names_are_scrubbed(self):
        for name in (
            "F2_FAKE_API_KEY",
            "F2_FAKE_ACCESS_TOKEN",
            "F2_FAKE_SECRET",
            "F2_FAKE_PASSWORD",
            "f2_fake_lower_key",
        ):
            self.assertIsNone(self.report["markers"][name], name)

    def test_dsh_names_are_scrubbed(self):
        self.assertIsNone(self.report["markers"]["DSH_F2_MARKER"])
        self.assertEqual(self.report["dsh"], [])

    def test_store_only_key_never_appears(self):
        self.assertFalse(self.report["store"])

    def test_runtime_keys_are_exactly_the_dsh_scrub(self):
        # Same function, no second rule: the runtime sees scrubbedParentEnv's names.
        self.assertEqual(self.report["extra"], [])
        self.assertEqual(self.report["missing"], [])

    def test_path_is_the_scrubbed_path_behind_the_plugin_tools(self):
        self.assertEqual(
            self.report["path"],
            f"{self.result['toolBin']}:{self.result['scrubbedPath']}",
        )


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F2Ac3ShEnvTargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cell = f15_env.run_scenario("f2-sh")["envCell"]

    def test_overrides_empty_stdin_and_no_terminal(self):
        self.assertEqual(self.cell["outcome"], {"kind": "ok"})
        self.assertTrue(
            self.cell["outputs"][0]["text"].endswith(
                "1|dumb|cat|cat\nrc=1\nnot a tty\n"
            )
        )


if __name__ == "__main__":
    unittest.main()
