"""system-prompt-slots AC-1, AC-2, AC-3 (integration half), AC-4 (host half) and R5 on the target DSH.

One helper process per scenario (helpers/sps-target-dsh.mts): the real host
and preset plugins, the target's MockAdapter as the model, slots applied
through the host's management RPC as the client does. The browser halves of
AC-4 and AC-5 are a walk with screenshots, recorded on the acceptance task.
"""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f1_env  # noqa: E402

HELPER = HELPERS / "sps-target-dsh.mts"


def header(index: int, source: str) -> str:
    return f"\n===== additional section {index}: {source} =====\n"


def run(name: str) -> dict:
    return f1_env.run_scenario(name, helper_source=HELPER, timeout=240)


@unittest.skipIf(f1_env.skip_reason() is not None, f1_env.skip_reason() or "")
class SlotsApplyInHistory(unittest.TestCase):
    """AC-1 and AC-3 on a route that reads the newest system message anywhere (DeepSeek)."""

    ROUTE = "in-history"

    @classmethod
    def setUpClass(cls):
        cls.r = run(f"apply:{cls.ROUTE}")

    def test_the_applied_slots_follow_the_fixed_prompt_byte_for_byte(self):
        r = self.r
        self.assertEqual(
            r["expectedOne"],
            r["systemPrompt"]
            + header(1, "text")
            + "Be terse.\n"
            + header(2, "role.md")
            + "You review code.\n",
        )
        self.assertEqual(r["one"]["request"], [r["expectedOne"]])
        self.assertEqual(r["first"]["bytes"], [9, 17])
        self.assertEqual(r["first"]["total"], 26)

    def test_a_mid_session_apply_replaces_the_one_system_node(self):
        r = self.r
        self.assertEqual(r["two"]["request"], [r["expectedTwo"]])
        self.assertEqual(
            r["two"]["surface"], [{"position": 0, "text": r["expectedTwo"]}]
        )

    def test_a_refused_apply_leaves_the_last_successful_one_in_effect(self):
        r = self.r
        self.assertEqual(r["refused"]["error"], "invalid")
        self.assertEqual(
            [(i["index"], i["reason"]) for i in r["refused"]["issues"]],
            [(1, "not-found")],
        )
        self.assertEqual(r["three"]["request"], [r["expectedTwo"]])
        self.assertEqual(
            r["three"]["surface"], [{"position": 0, "text": r["expectedTwo"]}]
        )

    def test_without_slots_the_prompt_is_the_fixed_text_alone(self):
        none = self.r["none"]
        self.assertEqual(none["request"], [self.r["systemPrompt"]])
        self.assertEqual(
            none["surface"], [{"position": 0, "text": self.r["systemPrompt"]}]
        )
        self.assertEqual(
            none["get"], {"ok": True, "slots": [], "bytes": [], "total": 0, "stale": []}
        )


class SlotsApplyLeading(SlotsApplyInHistory):
    """The same on a route that reads only the leading system message."""

    ROUTE = "leading"


@unittest.skipIf(f1_env.skip_reason() is not None, f1_env.skip_reason() or "")
class SlotsRestart(unittest.TestCase):
    """AC-2: a host restart."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("restart")

    def test_sent_slots_survive_without_rereading_the_file(self):
        r = self.r
        self.assertEqual(
            r["shown"]["slots"],
            [
                {"kind": "text", "text": "Be terse.", "order": 10},
                {"kind": "file", "path": "role.md", "order": 20},
            ],
        )
        self.assertTrue(r["sent"][0].endswith(header(2, "role.md") + "Sent version.\n"))
        self.assertEqual(r["sentAfter"]["request"], r["sent"])
        self.assertEqual(len(r["sentAfter"]["surface"]), 1)

    def test_applied_but_not_sent_with_the_file_kept_is_sent_as_applied(self):
        kept = self.r["kept"]
        self.assertEqual(
            kept["get"]["slots"], [{"kind": "file", "path": "kept.md", "order": 10}]
        )
        expected = self.r["systemPrompt"] + self.r["header1"] + "Pending, kept.\n"
        self.assertEqual(kept["request"], [expected])
        self.assertEqual(kept["surface"], [{"position": 0, "text": expected}])

    def test_applied_but_not_sent_with_the_file_changed_sends_the_last_sent(self):
        changed = self.r["changed"]
        self.assertEqual(changed["get"]["error"], "record-unreadable")
        self.assertIn(
            "moving.md changed after it was applied", changed["get"]["detail"]
        )
        self.assertEqual(changed["request"], changed["firstSent"])
        self.assertEqual(len(changed["surface"]), 1)
        self.assertTrue(self.r["recovered"]["ok"])


@unittest.skipIf(f1_env.skip_reason() is not None, f1_env.skip_reason() or "")
class SlotsFork(unittest.TestCase):
    """AC-2: a forked session; R7 does not apply the preset's slots to it."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("fork")

    def test_the_fork_shows_and_sends_what_its_source_sent(self):
        r = self.r
        self.assertEqual(
            r["shown"]["slots"],
            [
                {"kind": "file", "path": "role.md", "order": 10},
                {"kind": "text", "text": "Be terse.", "order": 20},
            ],
        )
        self.assertIn("Source version.", r["sent"][0])
        self.assertEqual(r["request"], r["sent"])
        self.assertEqual(r["surface"], [{"position": 0, "text": r["sent"][0]}])


@unittest.skipIf(f1_env.skip_reason() is not None, f1_env.skip_reason() or "")
class SlotsPreset(unittest.TestCase):
    """AC-4, host half: preset slots on a new session."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("preset")

    def test_preset_slots_are_in_the_first_request_without_any_action(self):
        r = self.r
        self.assertEqual(len(r["withSlots"]["before"]["slots"]), 2)
        self.assertEqual(r["withSlots"]["request"], [r["expected"]])

    def test_a_missing_preset_file_splices_nothing_and_does_not_block(self):
        missing = self.r["missing"]
        self.assertEqual(missing["get"]["error"], "auto-apply-failed")
        self.assertIn("gone.md does not exist", missing["get"]["detail"])
        self.assertEqual(missing["request"], [self.r["systemPrompt"]])
        self.assertEqual(missing["turnEnds"], ["completed"])

    def test_the_default_preset_has_no_slots(self):
        self.assertEqual(self.r["plain"]["slots"], [])


@unittest.skipIf(f1_env.skip_reason() is not None, f1_env.skip_reason() or "")
class SlotsSwap(unittest.TestCase):
    """R5: the replaced head node is no barrier; cycles before and after the apply still leave."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("swap")

    def test_cycles_before_and_after_the_apply_are_swapped_out(self):
        r = self.r
        self.assertIsNotNone(r["replaceSeq"])
        swapped = [cycle for cycle in r["cycles"] if cycle["swapped"]]
        self.assertTrue([cycle for cycle in swapped if cycle["first"] < r["applySeq"]])
        self.assertTrue(
            [cycle for cycle in swapped if cycle["first"] > r["replaceSeq"]]
        )
        self.assertFalse([cycle for cycle in r["cycles"] if cycle["fixed"]])

    def test_one_system_node_and_both_turns_completed(self):
        r = self.r
        self.assertEqual(len(r["surface"]), 1)
        self.assertEqual(r["surface"][0]["position"], 0)
        self.assertTrue(
            r["surface"][0]["text"].endswith(
                header(1, "text") + "Applied mid-session.\n"
            )
        )
        self.assertEqual(r["lastRequestSystem"], [r["surface"][0]["text"]])
        self.assertEqual(r["turnEnds"], ["completed", "completed"])


if __name__ == "__main__":
    unittest.main()
