"""Unit: two host execute races found in review.

1. A cancel that lands while the host is still preparing (admission,
   connect, status) stops the code before it is sent.
2. Code that was sent, followed by a lost reply and no proof of death, is
   reported as "sent, result unknown" with a ref, never as "not executed".
"""

import json
import os
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
HELPER = Path(__file__).resolve().parent / "helpers" / "f15_unit.mjs"
PLUGIN = ROOT / "packages" / "dsh-plugin"


@unittest.skipUnless(
    (PLUGIN / "dist" / "runtime-manager.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class HostExecuteRacesUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            ["node", str(HELPER), "executeRaces"],
            env={**os.environ, "F15_PLUGIN_ROOT": str(PLUGIN)},
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise AssertionError(
                f"helper failed:\n{completed.stdout}\n{completed.stderr}"
            )
        cls.result = json.loads(completed.stdout.strip().splitlines()[-1])

    def test_cancel_during_status_never_sends_the_code(self):
        self.assertEqual(self.result["calls"], ["status"])
        self.assertEqual(self.result["cancelled"]["outcome"], {"kind": "interrupted"})

    def test_lost_reply_after_send_is_unknown_not_unexecuted(self):
        self.assertEqual(self.result["sentCode"], 'open("f", "a").write("x")')
        outcome = self.result["lost"]["outcome"]
        self.assertEqual(outcome["kind"], "result_unknown")
        self.assertTrue(outcome["runtimeId"].startswith("rt1_"))
        self.assertTrue(outcome["executionId"].startswith("ex1_"))

    def test_the_model_is_told_the_result_is_unknown_with_a_ref(self):
        text = self.result["lostText"]
        self.assertIn("whether it ran cannot be confirmed", text)
        self.assertIn(
            f"ref: {self.result['lost']['outcome']['runtimeId'][4:12]}/", text
        )
        self.assertNotIn("was not executed", text)


if __name__ == "__main__":
    unittest.main()
