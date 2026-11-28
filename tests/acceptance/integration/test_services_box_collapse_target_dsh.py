"""services-box-collapse AC-1 on the target DSH: the marked row, Update, and what the model is sent.

One helper process (helpers/sip-target-dsh.mts, scenario `stale`): the real host and preset
plugins, real runtimes, the target's MockAdapter as the model, and two test services whose
instructions come from files, the same world the service-instructions-prompt scenarios use.
The browser half of AC-1 is a walk with screenshots.
"""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_host_services_target_dsh as harness  # noqa: E402

f1_env = harness.f1_env
runtime_env = harness.runtime_env
HELPER = harness.HELPERS / "sip-target-dsh.mts"


def run(name: str) -> dict:
    harness.HOMES.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix="sbc-", dir=harness.HOMES))
    try:
        return f1_env.run_scenario(
            name,
            helper_source=HELPER,
            timeout=300,
            extra_env={
                "DSH_HOME": str(home),
                "F1_PYTHON": str(runtime_env.ensure(str(f1_env.PINNED_PYTHON))),
                "F61_MOCK": str(harness.MOCK),
                "F61_MOCK_PYTHON": str(
                    runtime_env.ensure(
                        str(f1_env.PINNED_PYTHON), runtime_env.TEST_SERVICE_LOCK
                    )
                ),
            },
        )
    finally:
        f1_env._stop_leftovers(home)
        shutil.rmtree(home, ignore_errors=True)


@unittest.skipUnless(harness.skip_reason() is None, harness.skip_reason() or "")
class ServicesBoxCollapseAc1Stale(unittest.TestCase):
    """AC-1: a session made before the default order is not marked, then is, then is not."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("stale")

    def test_a_session_made_before_the_default_order_is_not_marked(self):
        self.assertEqual(self.r["beforeDefault"], [])
        self.assertEqual(self.r["beforeCopies"], ["beta"])
        # Nothing of alpha's reaches the model either.
        self.assertEqual(self.r["beforeStep"], self.r["expected"]["beforeStep"])
        self.assertNotIn("service alpha/a", self.r["beforeStep"])

    def test_a_new_session_with_an_open_service_is_not_marked(self):
        self.assertEqual(self.r["opened"], [])
        self.assertEqual(self.r["openedStep"], self.r["expected"]["openedStep"])

    def test_the_default_order_marks_the_row_and_update_clears_it(self):
        # The default order arriving is what makes Update change this session's copy.
        self.assertEqual(self.r["marked"], ["alpha"])
        self.assertEqual(self.r["markedKeys"], ["copies", "updatable"])
        self.assertEqual(self.r["updated"], [])
        self.assertEqual(
            self.r["updatedCopy"],
            [{"id": "a", "title": "Alpha rules", "text": "Use alpha first.", "order": 150, "include": True}],
        )
        # The next step sends the section Update copied.
        self.assertEqual(self.r["afterStep"], self.r["expected"]["afterStep"])
        self.assertIn("service alpha/a", self.r["afterStep"])


if __name__ == "__main__":
    unittest.main()
