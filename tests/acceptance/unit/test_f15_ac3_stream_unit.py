"""AC-3 unit: the selection stream sends one ready invalidation, coalesces, and aborts."""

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


def run_scenario(name: str) -> dict:
    completed = subprocess.run(
        ["node", str(HELPER), name],
        env={**os.environ, "F15_PLUGIN_ROOT": str(PLUGIN)},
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
    (PLUGIN / "dist" / "selection-stream.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class F15Ac3StreamUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run_scenario("selectionStream")

    def test_first_item_is_the_ready_item_carrying_the_selection_now(self):
        self.assertTrue(self.result["firstIsReady"])

    def test_each_change_arrives_with_its_own_value_in_order(self):
        self.assertEqual(self.result["toEmpty"]["current"], None)
        self.assertEqual(
            self.result["rebound"]["current"], "rt1_22222222-2222-4222-8222-222222222222"
        )
        self.assertIsNone(self.result["third"]["current"])
        self.assertTrue(self.result["done"])
        self.assertEqual(self.result["unsubscribed"], 1)
        self.assertTrue(self.result["preDone"])

    def test_another_sessions_change_never_reaches_this_stream(self):
        # runtime-quick-bind AC-5: the runtime set has its own stream, so a
        # selection event is never another session's.
        self.assertFalse(self.result["otherSessionWoke"])


@unittest.skipUnless(
    (PLUGIN / "dist" / "selection-stream.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class JobsStreamUnit(unittest.TestCase):
    """The job-list stream: its own event, so a job ending never invalidates a selection."""

    @classmethod
    def setUpClass(cls):
        cls.result = run_scenario("jobsStream")

    def test_one_item_on_subscribing_then_one_per_change_coalesced(self):
        self.assertEqual(self.result["first"], {"v": 1})
        self.assertEqual(self.result["coalesced"], {"v": 1})
        self.assertFalse(self.result["wokeWithoutChange"])
        self.assertEqual(self.result["next"], {"v": 1})

    def test_abort_ends_the_stream_and_releases_the_subscription(self):
        self.assertTrue(self.result["done"])
        self.assertEqual(self.result["unsubscribed"], 1)

    def test_an_unknown_version_or_an_extra_field_is_rejected(self):
        self.assertEqual(self.result["parsed"], {"v": 1})
        self.assertEqual(self.result["rejected"], [True] * 5)


if __name__ == "__main__":
    sys.exit(unittest.main())
