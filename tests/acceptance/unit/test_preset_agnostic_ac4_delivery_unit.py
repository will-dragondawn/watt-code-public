"""preset-agnostic AC-4 unit: job-notice delivery lives only on the host side.

The preset plugin is instantiated once per preset, so any delivery code left in
it would deliver once per preset again. The delivery entry (deliverPending) and
the job-end subscription exist only in the host's modules.
"""

import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
PRESET = "packages/dsh-plugin/src/index.ts"
HOST_SIDE = {"packages/dsh-plugin/src/job-delivery.ts"}


def files_with(word: str) -> set[str]:
    listed = subprocess.run(
        ["git", "grep", "-l", "-w", word, "--", "packages"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return {name for name in listed.stdout.split() if "tests" not in Path(name).parts}


class PresetAgnosticAc4DeliveryUnit(unittest.TestCase):
    def test_deliver_pending_is_only_in_the_host_delivery_module(self):
        self.assertEqual(files_with("deliverPending"), HOST_SIDE)

    def test_the_preset_plugin_neither_subscribes_nor_hands_over_job_notices(self):
        text = (ROOT / PRESET).read_text(encoding="utf-8")
        for word in (
            "subscribeJobEnded",
            "pendingJobEnds",
            "acknowledgeJobNotices",
            "jobNoticeMessage",
            ".followup(",
        ):
            self.assertNotIn(word, text, word)


if __name__ == "__main__":
    unittest.main()
