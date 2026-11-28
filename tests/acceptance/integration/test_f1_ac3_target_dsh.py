"""AC-3 target-DSH: invariant boundaries are not broken.

One oversized show_to_llm result is capped at the exit and returned unchanged
(no second truncation); a fake credential marker in the host environment never
reaches the executor's environment, argv or project data; loading from the old
DSH home or a symlink alias is refused.
"""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f1_env  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
RUNTIME = ROOT / "packages" / "runtime" / "watt_code_runtime"
sys.path.insert(0, str(RUNTIME))
import output as watt_code_output  # noqa: E402


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class F1Ac3TargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.oversize = f1_env.run_scenario("ac3-oversize")
        cls.env = f1_env.run_scenario("ac3-env")
        cls.oldhome = f1_env.run_scenario("ac3-oldhome")

    def test_oversized_output_is_capped_at_the_exit_only(self):
        expected = "🔵 [INFO] " + watt_code_output.bound_log_message(
            "X" * 5000, 10**9, 2048 - 12
        )
        self.assertEqual(self.oversize["toolResult"], expected)
        self.assertLessEqual(len(self.oversize["toolResult"].encode("utf-8")), 2048)
        self.assertIn(
            "[truncated by show_to_llm: 1989 of 5000 bytes]",
            self.oversize["toolResult"],
        )

    def test_fake_credential_never_reaches_the_executor(self):
        result = self.env["toolResult"]
        self.assertIn("🔵 [INFO] absent", result)
        self.assertNotIn("f1-fake-credential-marker", result)
        self.assertIn("🔵 [INFO] argv clean", result)
        self.assertIn("watt_code_runtime/server.py", result)
        self.assertRegex(result, r"--runtime-id rt1_\S+")
        # The socket lives under the fixed short root, whatever the checkout path.
        self.assertRegex(result, r"--socket /opt/wc/\S+")

    def test_old_home_and_alias_are_refused(self):
        self.assertIn("refusing to load", self.oldhome["oldHome"])
        self.assertIn("refusing to load", self.oldhome["alias"])
        self.assertEqual(self.oldhome["elsewhere"], "allowed")
        # Unset DSH_HOME falls back to ~/.dsh in the target, which is the old home.
        self.assertIn("refusing to load", self.oldhome["unset"])


if __name__ == "__main__":
    unittest.main()
