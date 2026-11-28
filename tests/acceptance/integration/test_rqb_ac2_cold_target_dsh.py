"""runtime-quick-bind AC-2 regression: a session nobody has opened can be bound.

After a restart every session has no live agent until someone opens it. The
host must take such a session's directory from its stored header, otherwise
create/select fail with "the session working directory is not available" for
exactly the sessions the recovery list exists for.
"""

import sys
import unittest
from pathlib import Path

SERIAL_REASON = (
    "target-DSH integration boots a harness and a real runtime; serial keeps "
    "processes and the fixed socket root bounded"
)
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class RuntimeQuickBindColdSession(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f15_env.run_scenario("rqb-cold-session")

    def test_a_session_without_a_live_agent_can_be_created_and_selected(self):
        """AC-2/AC-3: the stored header supplies the directory; no agent resume is needed."""
        self.assertEqual(self.r["createResult"], "ok")
        self.assertEqual(self.r["selectResult"], "ok")
        self.assertIsNotNone(self.r["bound"])
        self.assertEqual(self.r["resumes"], 0)


if __name__ == "__main__":
    sys.exit(unittest.main())
