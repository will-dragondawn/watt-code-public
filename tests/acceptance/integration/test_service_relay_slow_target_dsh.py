"""service-relay AC-3, the slow half: 310 s of silence, then the answer through svc_bg.

About 5.5 minutes, so it has its own tag and is not part of ``--tag target-dsh``.
It runs only when the owner asks for it by name, and the entry refuses the tag
unless ``WATT_CODE_RUN_RELAY_SLOW=1`` is set as well:
``WATT_CODE_RUN_RELAY_SLOW=1 python3 scripts/test.py --tag relay-slow --skip-unit``.
The scenario is ``relayslow`` in the F6.1 helper.
"""

import re
import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "relay-slow"

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_service_relay_target_dsh as relay  # noqa: E402


@unittest.skipUnless(relay.skip_reason() is None, relay.skip_reason() or "")
class ServiceRelaySlow(unittest.TestCase):
    """AC-3: 310 s of silence, then the answer."""

    @classmethod
    def setUpClass(cls):
        cls.r = relay.run("relayslow", timeout=480)

    def test_the_answer_arrives_through_svc_bg(self):
        shown = next(text for text in self.r["tools"] if "answer to q" in text)
        seconds = int(re.search(r", (\d+)\]$", shown).group(1))
        self.assertEqual(shown, f"{relay.INFO}['answer to q', {seconds}]")
        self.assertGreaterEqual(seconds, 310)


if __name__ == "__main__":
    unittest.main()
