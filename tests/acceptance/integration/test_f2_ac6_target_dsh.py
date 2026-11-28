"""F2 AC-6 target-DSH: the real request carries the fixed sh text; the tool list is unchanged."""

import json
import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402

RUNTIME = f15_env.ROOT / "packages" / "runtime" / "watt_code_runtime"
sys.path.insert(0, str(RUNTIME))
import shell  # noqa: E402


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F2Ac6ShTargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = f15_env.run_scenario("f2-sh")

    def test_the_request_carries_the_fixed_text(self):
        request = json.loads(self.result["firstRequest"])
        self.assertTrue(any(shell.SH_DOC in text for text in strings(request)))

    def test_no_new_tool(self):
        self.assertEqual(
            # F2 added no tool; F2.5's wait is the only addition since.
            sorted(self.result["tools"]),
            ["complete", "execute_code", "give_up", "wait"],
        )


if __name__ == "__main__":
    unittest.main()
