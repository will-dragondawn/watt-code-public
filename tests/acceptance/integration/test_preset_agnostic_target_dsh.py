"""preset-agnostic AC-2, AC-3 on the target DSH: two presets that are not `watt-code`.

Presets `alpha` and `beta` both carry the real Watt Code preset plugin, and one
session of each is open at the same time (helpers/pa-target-dsh.mts).
"""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f1_env  # noqa: E402

HELPER = HELPERS / "pa-target-dsh.mts"
TOOLS = ["complete", "execute_code", "give_up", "wait"]


def run(name: str) -> dict:
    return f1_env.run_scenario(name, helper_source=HELPER, timeout=180)


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac2BothSessionsAreWattCode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac2")

    def test_both_sessions_have_only_the_four_tools(self):
        for preset in ("alpha", "beta"):
            self.assertEqual(self.r[preset]["tools"], TOOLS, preset)

    def test_both_sessions_got_a_runtime_created_and_selected(self):
        for preset in ("alpha", "beta"):
            self.assertEqual(self.r[preset]["runtimes"], ["in-use"], preset)
            self.assertTrue(self.r[preset]["bound"], preset)

    def test_each_session_has_the_fixed_prompt_and_its_own_initial_slot(self):
        for preset in ("alpha", "beta"):
            self.assertTrue(self.r[preset]["fixedPrompt"], preset)
            self.assertTrue(self.r[preset]["ownSlot"], preset)
            self.assertFalse(self.r[preset]["otherSlot"], preset)


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac3IdleWake(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac3-idle")

    def test_the_host_subscribes_to_job_ends_once(self):
        self.assertEqual(self.r["subscriptions"], 1)

    def test_alpha_gets_one_notice_and_one_wake(self):
        self.assertEqual(self.r["alpha"]["notices"], 1)
        self.assertEqual(self.r["alpha"]["handed"], 1)
        self.assertEqual(self.r["alpha"]["turns"], 2)
        self.assertEqual(self.r["wakeNotices"], 1)

    def test_beta_gets_none(self):
        self.assertEqual((self.r["beta"]["notices"], self.r["beta"]["handed"]), (0, 0))
        self.assertEqual(self.r["beta"]["turns"], 1)

    def test_one_pre_step_per_step_and_one_steer_per_natural_stop(self):
        for preset in ("alpha", "beta"):
            self.assertEqual(
                self.r[preset]["preSteps"], self.r[preset]["steps"], preset
            )
        self.assertEqual((self.r["alpha"]["steers"], self.r["beta"]["steers"]), (0, 1))


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac3Busy(unittest.TestCase):
    def test_the_next_step_of_busy_alpha_has_exactly_one_notice(self):
        r = run("ac3-busy")
        self.assertEqual(r["nextStepNotices"], 1)
        self.assertEqual(
            (r["alpha"]["notices"], r["alpha"]["handed"], r["alpha"]["turns"]),
            (1, 1, 1),
        )
        self.assertEqual((r["beta"]["notices"], r["beta"]["handed"]), (0, 0))
        for preset in ("alpha", "beta"):
            self.assertEqual(r[preset]["preSteps"], r[preset]["steps"], preset)


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac3CancelRequeue(unittest.TestCase):
    def test_a_cancelled_queued_notice_reaches_the_next_turn_once(self):
        r = run("ac3-cancel")
        # The cancel does not wake alpha and the notice is not in its log yet.
        self.assertEqual(
            (r["afterCancel"]["alpha"]["notices"], r["afterCancel"]["alpha"]["turns"]),
            (0, 1),
        )
        self.assertEqual(r["nextTurnNotices"], 1)
        self.assertEqual(
            (r["alpha"]["notices"], r["alpha"]["handed"], r["alpha"]["turns"]),
            (1, 1, 2),
        )
        self.assertEqual((r["beta"]["notices"], r["beta"]["handed"]), (0, 0))


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac3Restart(unittest.TestCase):
    def test_a_job_ended_while_dsh_was_down_reaches_idle_alpha_once(self):
        r = run("ac3-restart")
        self.assertEqual(r["before"]["alpha"]["notices"], 0)
        self.assertEqual(r["subscriptions"], 1)
        self.assertEqual(r["resumes"], {"alpha": 1})
        self.assertEqual(r["wakeNotices"], 1)
        self.assertEqual(
            (
                r["after"]["alpha"]["notices"],
                r["after"]["alpha"]["handed"],
                r["after"]["alpha"]["requests"],
            ),
            (1, 1, 1),
        )
        self.assertEqual(
            (r["after"]["beta"]["notices"], r["after"]["beta"]["requests"]), (0, 0)
        )


if __name__ == "__main__":
    unittest.main()
