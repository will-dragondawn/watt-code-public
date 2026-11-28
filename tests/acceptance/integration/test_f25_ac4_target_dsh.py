"""F2.5 AC-4 target-DSH: the panel's job list and stop (the browser walk is separate evidence)."""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
class F25Ac4PanelTargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = f15_env.run_scenario("f25-panel-stop")

    def test_the_list_shows_the_running_job_and_real_paths(self):
        (job,) = self.r["listedJobs"]
        self.assertEqual(job["purpose"], "a long panel job")
        self.assertIn("sleep 600", job["args"])
        self.assertTrue(job["startedAt"])
        self.assertTrue(self.r["filesExist"])
        self.assertTrue(self.r["commandsLogPath"].endswith("/commands.log"))
        self.assertTrue(self.r["commandsLogExists"])

    def test_stop_ends_the_group_and_the_job_leaves_the_list(self):
        self.assertEqual(self.r["alive"], [False, False])
        self.assertEqual(self.r["afterJobs"], [])

    def test_the_agent_is_told_the_user_stopped_it(self):
        job_id = self.r["listedJobs"][0]["id"]
        self.assertIn(
            f"Background job {job_id} was stopped by the user.", self.r["wakeRequest"]
        )
        (notice,) = self.r["notices"]
        self.assertEqual(
            notice["source"]["summary"],
            f"Background job {job_id} was stopped by the user.",
        )
        self.assertNotEqual(self.r["returncode"], "🔵 [INFO] None")

    def test_stopping_a_finished_job_is_an_error_not_a_fake_success(self):
        self.assertEqual(self.r["unknownCode"], "BAD_REQUEST")


if __name__ == "__main__":
    unittest.main()
