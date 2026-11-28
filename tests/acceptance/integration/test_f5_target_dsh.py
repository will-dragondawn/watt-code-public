"""F5 AC-1 to AC-5 on the target DSH: the real plugins, the target's MockAdapter with scripted usage.

One helper process per scenario (see helpers/f5-target-dsh.mts): the base probe
and a swap seen in the next request, the rebuild from the log with its negative
controls and a restart (AC-1, AC-2, AC-3); failing probes (AC-1); nothing left
to swap (AC-4); the settings RPC (AC-5).
"""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f1_env  # noqa: E402

HELPER = HELPERS / "f5-target-dsh.mts"
SYSTEM = "system:# COMMAND CENTER\n`execut"
STEER = "user:Continue using execute_c"
STUCK = "Context unhealthy: the most recent content exceeds the high watermark and nothing can be swapped out; this turn ends."


def placeholder(first: int, last: int) -> str:
    return (
        f"user:[context swapped out: cycles {first:06d}-{last:06d} ({last - first + 1:06d} cycles) "
        "are no longer in your context; the original messages are kept in the session log]"
    )


def run(name: str) -> dict:
    return f1_env.run_scenario(name, helper_source=HELPER, timeout=240)


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class F5Ac1Ac2Ac3Swap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("swap")

    def test_one_base_probe_with_the_sessions_system_and_tools(self):
        r = self.r
        self.assertEqual(r["probes"], 1)
        self.assertEqual(r["probeMaxTokens"], 8)
        self.assertEqual(r["probeMessages"], [SYSTEM, "user:Reply with the single to"])
        self.assertTrue(r["probeSystemSame"])
        self.assertTrue(r["probeToolsSame"])
        self.assertFalse(r["probeHasSessionId"])
        self.assertFalse(r["instructionInNormalRequests"])
        self.assertEqual(len(r["probeRecords"]), 1)
        record = r["probeRecords"][0]
        self.assertEqual(
            (record["status"], record["input"], record["ignorable"]), ("ok", 1000, True)
        )

    def test_the_request_after_the_high_watermark_carries_the_placeholder(self):
        requests = self.r["requests"]
        cycle = ["assistant:thinking", STEER]
        # Inputs 2,000 / 3,500 / 5,000 / 6,500: the fourth reply reaches 60% of 10,000.
        self.assertEqual(requests[3], [SYSTEM, "user:first task"] + cycle * 3)
        # Low 30%: need 3,500, cycles 1-3 (1,500 each); cycle 0 (the human message) and the newest stay.
        self.assertEqual(
            requests[4], [SYSTEM, "user:first task", placeholder(1, 3)] + cycle
        )
        first = self.r["prunes"][0]
        self.assertEqual(first["shadowedTokenCount"], 4500)
        self.assertEqual(len(first["shadowedSeqs"]), 6)

    def test_the_cycle_open_at_the_swap_is_measured(self):
        # 6,200 - 6,500 + 4,500 = 4,200; no unknown or anomaly cycle with a good probe.
        self.assertEqual(
            self.r["ledgerAfterTurn1"],
            [
                [0, "measured", 1000, False],
                [1, "measured", 1500, True],
                [2, "measured", 1500, True],
                [3, "measured", 1500, True],
                [4, "measured", 4200, False],
                [5, "open", 0, False],
            ],
        )

    def test_the_next_turn_merges_the_back_block_into_the_front(self):
        # Need 6,200 - 3,000: cycle 0 (1,000), the old block, cycle 4 (4,200); one placeholder is left.
        self.assertEqual(
            self.r["requests"][5],
            [
                SYSTEM,
                placeholder(0, 4),
                "assistant:<tool-call>",
                "tool:done",
                "user:second task",
            ],
        )
        self.assertEqual(self.r["prunes"][1]["shadowedTokenCount"], 5200)
        self.assertEqual(self.r["placeholdersOnSurface"], 1)
        # 3,000 - 6,200 + 5,200 = 2,000.
        self.assertEqual(self.r["ledger"][5], [5, "measured", 2000, False])
        self.assertEqual([end["kind"] for end in self.r["turnEnds"]], ["completed"] * 2)

    def test_each_swap_records_what_triggered_it_and_what_left(self):
        tail = "The original content is still saved in full in the session log; the conversation shown here is not affected."
        self.assertEqual(
            self.r["summaries"],
            [
                "Input 6,500 tokens reached the high watermark 6,000; swapped out cycle 1–3\nThis swap moved 3 cycles, 4,500 tokens in total. "
                + tail,
                # The old block (cycles 1-3) lies between the two newly moved cycles.
                "Input 6,200 tokens reached the high watermark 6,000; swapped out cycle 0 and cycle 4\nThis swap moved 2 cycles, 5,200 tokens in total. "
                + tail,
            ],
        )

    def test_the_swap_is_rebuilt_from_the_log(self):
        r = self.r
        self.assertTrue(r["rebuiltEqualsLive"])
        self.assertTrue(r["controlWithoutSwapDetected"])
        self.assertTrue(r["controlInMemoryDropDetected"])
        self.assertTrue(r["originalsUnchanged"])

    def test_a_restart_continues_with_the_same_ledger_and_request(self):
        r = self.r
        self.assertTrue(r["restartRequestEqual"])
        self.assertTrue(r["restartLedgerEqual"])
        # The log already holds the probe record: no second probe.
        self.assertEqual((r["restartProbes"], r["restartProbeRecords"]), (0, 1))


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class F5Ac1ProbeFailures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("probe")

    def test_a_failed_probe_is_recorded_once_and_the_conversation_goes_on(self):
        for mode in ("throw", "no-usage", "hang"):
            with self.subTest(mode):
                run_ = self.r[mode]
                self.assertEqual(run_["probes"], 1)
                self.assertEqual(len(run_["records"]), 1)
                self.assertEqual(run_["records"][0]["status"], "failed")
                self.assertEqual(run_["normalRequests"], 2)
                self.assertEqual(run_["turnEnds"], ["completed", "completed"])
                self.assertEqual(run_["cycleZero"][:3], [0, "unknown", 0])

    def test_a_restart_without_a_record_writes_failed_and_sends_nothing(self):
        lost = self.r["lost"]
        self.assertFalse(lost["seedHadRecord"])
        self.assertEqual(lost["probes"], 0)
        self.assertEqual(len(lost["records"]), 1)
        self.assertEqual(
            (lost["records"][0]["status"], lost["records"][0]["reason"]),
            ("failed", "lost"),
        )
        self.assertEqual(lost["normalRequests"], 1)


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class F5Ac4Stuck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("stuck")

    def test_the_turn_ends_with_the_fixed_error_and_no_request(self):
        r = self.r
        self.assertEqual(r["normalRequests"], 2)
        self.assertEqual(
            r["reason"],
            {"kind": "error", "error": {"message": STUCK, "code": "UNKNOWN"}},
        )
        self.assertTrue(r["exact"])
        self.assertEqual(r["surfaceEventsAfterLastReply"], [])
        self.assertEqual(r["swapEvents"], 0)
        self.assertTrue(r["storageUnchangedWhenStuck"])
        self.assertEqual(r["status"], "idle")

    def test_a_new_human_message_makes_it_movable_again(self):
        r = self.r
        self.assertEqual(r["normalRequestsAfter"], 3)
        self.assertEqual(r["prunesAfter"], 1)
        self.assertEqual(
            r["recoveredRequest"],
            [SYSTEM, placeholder(0, 1), "assistant:thinking", "user:second task"],
        )
        self.assertEqual(r["turnEnds"], ["error", "completed"])


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class F5Ac5SettingsRpc(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("settings")

    def test_defaults_and_refusals(self):
        r = self.r
        self.assertEqual(
            r["defaults"]["value"],
            {
                "settings": {
                    "v": 2,
                    "highPercent": 60,
                    "lowPercent": 20,
                    "keepCycles": 5,
                },
                "contextWindow": None,
                "error": None,
            },
        )
        for reply in [*r["refused"], r["badSession"]]:
            self.assertEqual((reply["ok"], reply["code"]), (False, "BAD_REQUEST"))

    def test_new_values_take_effect_at_the_next_check(self):
        r = self.r
        new = {"v": 2, "highPercent": 12.5, "lowPercent": 5, "keepCycles": 2}
        self.assertEqual(r["set"]["value"]["settings"], new)
        self.assertEqual(r["withSession"]["value"]["contextWindow"], 10000)
        self.assertIsNone(r["unknownSession"]["value"]["contextWindow"])
        # 1,300 >= 12.5% of 10,000 (the defaults would not swap); cycles 3 and 4 are kept by keepCycles 2.
        self.assertEqual(len(r["prunes"]), 1)
        self.assertEqual(r["prunes"][0]["shadowedTokenCount"], 200)
        self.assertEqual(
            r["requests"][4],
            [
                SYSTEM,
                "user:task",
                placeholder(1, 2),
                "assistant:thinking",
                STEER,
                "assistant:thinking",
                STEER,
            ],
        )

    def test_settings_survive_a_restart_and_a_damaged_record_falls_back(self):
        r = self.r
        self.assertEqual(
            r["afterRestart"]["value"]["settings"],
            {"v": 2, "highPercent": 12.5, "lowPercent": 5, "keepCycles": 2},
        )
        default = {"v": 2, "highPercent": 60, "lowPercent": 20, "keepCycles": 5}
        self.assertEqual(r["damaged"]["value"]["settings"], default)
        self.assertIn("the defaults are in use", r["damaged"]["value"]["error"])
        self.assertEqual(r["damagedServiceRead"]["settings"], default)
        self.assertIsNone(r["afterRepair"]["value"]["error"])


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class F5ModelSwitch(unittest.TestCase):
    """The step after a model switch plans with the newly selected model's window."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("model")

    def test_a_bigger_window_does_not_swap_at_the_old_watermark(self):
        r = self.r["toBigger"]
        self.assertEqual((r["prunesBefore"], r["prunes"]), (0, []))
        self.assertEqual(r["requestModel"], "big")
        self.assertEqual(r["loggedWindows"], [10000, 100000])
        self.assertNotIn("[context swapped out", " ".join(r["request"]))
        self.assertEqual(r["turnEnds"], ["completed", "completed"])

    def test_a_smaller_window_swaps_on_the_first_step(self):
        r = self.r["toSmaller"]
        self.assertEqual(r["prunesBefore"], 0)
        # 6,500 >= 60% of 10,000; low 30%: need 3,500, cycles 0-2 (1,000 + 1,500 + 1,500).
        self.assertEqual(len(r["prunes"]), 1)
        self.assertEqual(r["prunes"][0]["shadowedTokenCount"], 4000)
        self.assertEqual(r["requestModel"], "mock")
        self.assertEqual(r["request"][1], placeholder(0, 2))
        self.assertEqual(r["turnEnds"], ["completed", "completed"])


if __name__ == "__main__":
    unittest.main()
