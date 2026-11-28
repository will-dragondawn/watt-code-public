"""F4 AC-1 on panda: the same inputs give the same problem set, and it loads on the Mac."""

import sys
import unittest
from pathlib import Path

SERIAL_REASON = (
    "every panda call replaces the same bench-code directory on the judge host"
)
REQUIRES = "panda"

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from watt_bench import panda_link, problem_sets  # noqa: E402


@unittest.skipUnless(panda_link.reachable(), "ssh panda is not reachable")
class PandaProblemSet(unittest.TestCase):
    def test_reproducible_and_loadable(self):
        inputs = (["psf/requests", "pallets/flask"], 4, 42)
        first = panda_link.make_problem_set(*inputs)
        second = panda_link.make_problem_set(*inputs)
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertEqual(problem_sets.validate(first), first)
        self.assertEqual(len(first["instances"]), 4)
        self.assertEqual(
            {i["repo"] for i in first["instances"]}, {"psf/requests", "pallets/flask"}
        )


if __name__ == "__main__":
    unittest.main()
