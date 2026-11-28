"""F4 AC-4 on panda: a problem's gold patch is judged there and only the verdict comes back; its image is then dropped."""

import subprocess
import sys
import unittest
from pathlib import Path

SERIAL_REASON = (
    "every panda call replaces the same bench-code directory on the judge host"
)
REQUIRES = "panda"

BENCH = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BENCH))
from watt_bench import panda_link, problem_sets  # noqa: E402

INSTANCE = "pallets__flask-4045"


def image_count() -> int:
    listed = subprocess.run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            panda_link.HOST,
            "docker images --format '{{.Repository}}:{{.Tag}}'",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return listed.count(panda_link.image_name(INSTANCE))


@unittest.skipUnless(panda_link.reachable(), "the judge host is not reachable")
class PandaGold(unittest.TestCase):
    def test_gold_passes_and_the_image_is_dropped(self):
        record = problem_sets.load(BENCH / "problem-sets" / "784fb5b3-2.json")
        self.assertIn(INSTANCE, [i["id"] for i in record["instances"]])
        resolved = panda_link.gold_resolved(record, INSTANCE)
        self.assertIs(resolved, True)
        self.assertEqual(image_count(), 1)
        panda_link.remove_image(INSTANCE)
        self.assertEqual(image_count(), 0)


if __name__ == "__main__":
    unittest.main()
