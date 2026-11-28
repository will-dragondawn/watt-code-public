"""service-instructions-prompt AC-1 to AC-5 on the target DSH.

One helper process per scenario (helpers/sip-target-dsh.mts): the real host and
preset plugins, real runtimes, the target's MockAdapter as the model, and two
test services whose instructions come from files. Every change goes through
the host's management RPC, as the client does; what is compared is the system
prompt actually sent to the model. The browser halves of AC-4 and AC-6 are a
walk with screenshots.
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
SECTIONS = "plugin:watt-code/service-sections"
SLOTS = "plugin:watt-code/prompt-slots"


def run(name: str) -> dict:
    harness.HOMES.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix="sip-", dir=harness.HOMES))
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
class ServiceInstructionsPromptAc1First(unittest.TestCase):
    """AC-1: a new session's first request, and a service opened and closed."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("first")

    def test_the_copy_and_the_slots_are_in_the_log_before_the_first_request(self):
        log = self.r["logBeforeFirstRequest"]
        self.assertEqual(log[:2], [SECTIONS, SLOTS])
        self.assertNotIn("system/message", log)

    def test_the_first_request_has_the_sections_in_order(self):
        self.assertEqual(self.r["first"], self.r["expectedFirst"])
        self.assertIn(
            "\n===== additional section 2: service alpha/a =====\nUse alpha first.\n",
            self.r["first"],
        )
        self.assertNotIn("service beta", self.r["first"])
        self.assertEqual(self.r["systemNodes"], 1)

    def test_an_opened_service_is_there_from_the_next_step_and_gone_when_closed(self):
        self.assertTrue(self.r["switchOn"])
        self.assertEqual(self.r["opened"], self.r["expectedOpened"])
        self.assertEqual(self.r["closed"], self.r["expectedFirst"])
        # The switch writes no record: the copy is the one made at creation.
        self.assertEqual(self.r["sectionRecords"], 1)

    def test_a_session_of_the_default_preset_has_the_section_too(self):
        self.assertEqual(self.r["plain"], self.r["expectedPlain"])
        self.assertEqual(self.r["plainRecords"], [1, 0])

    def test_a_session_from_before_gets_no_copy_when_reopened(self):
        self.assertEqual(
            (self.r["oldRecordsOnOpen"], self.r["oldRecordsAfter"]), (0, 0)
        )
        self.assertEqual(self.r["oldCopies"], [])
        # Without a copy it has no service section.
        self.assertEqual(self.r["oldStep"], "")


@unittest.skipUnless(harness.skip_reason() is None, harness.skip_reason() or "")
class ServiceInstructionsPromptAc2Sessions(unittest.TestCase):
    """AC-2: a change reaches one session; a global default reaches later ones."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("sessions")

    def test_a_box_change_moves_this_sessions_sections_only(self):
        expected = self.r["expected"]
        self.assertEqual(
            self.r["before"], {"a": expected["both"], "b": expected["both"]}
        )
        self.assertEqual(
            self.r["after"], {"a": expected["aChanged"], "b": expected["both"]}
        )
        self.assertEqual(self.r["movedReplyKeys"], ["copies", "updatable"])

    def test_a_new_default_changes_no_existing_session(self):
        self.assertEqual(self.r["afterDefault"], self.r["after"])

    def test_a_session_made_afterwards_has_the_new_default(self):
        self.assertEqual(self.r["copyC"][0]["order"], 120)
        self.assertEqual(self.r["c"], self.r["expected"]["c"])

    def test_none_of_it_needed_an_apply(self):
        # One apply record each: the preset's, written when the session was made.
        self.assertEqual(self.r["slotRecords"], [1, 1])


@unittest.skipUnless(harness.skip_reason() is None, harness.skip_reason() or "")
class ServiceInstructionsPromptAc3Update(unittest.TestCase):
    """AC-3: what a service hands out later reaches a session only by Update."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("update")

    def test_a_refresh_changes_nothing_in_the_session(self):
        self.assertEqual(self.r["scannedBeta"], ["b1", "b3"])
        self.assertEqual(self.r["before"], self.r["expected"]["before"])
        self.assertEqual(self.r["afterRefresh"], self.r["before"])
        self.assertEqual(
            self.r["betaAfterRefresh"], [["b1", "Beta: one."], ["b2", "Beta: two.\n"]]
        )

    def test_nothing_says_the_service_changed(self):
        self.assertEqual(self.r["refreshReplyKeys"], ["copies", "updatable"])

    def test_update_takes_the_new_text_and_keeps_this_sessions_settings(self):
        self.assertEqual(
            self.r["betaAfterUpdate"],
            [
                {
                    "id": "b1",
                    "title": "Beta one",
                    "text": "Beta: one, rewritten.",
                    "order": 255,
                    "include": True,
                },
                {
                    "id": "b3",
                    "title": "Beta three",
                    "text": "Beta: three.",
                    "order": 270,
                    "include": True,
                },
            ],
        )
        self.assertEqual(self.r["afterUpdate"], self.r["expected"]["afterUpdate"])

    def test_a_removed_service_is_gone_until_update_after_it_is_registered_again(self):
        self.assertEqual(self.r["afterRemove"], self.r["expected"]["afterRemove"])
        self.assertTrue(self.r["newIdDiffers"])
        self.assertEqual(self.r["afterAdd"], self.r["expected"]["afterRemove"])
        self.assertTrue(self.r["updatableAfterAdd"])
        self.assertEqual(self.r["alphaCopiesAfterAdd"], [True])
        self.assertEqual(self.r["afterBack"], self.r["expected"]["afterUpdate"])
        self.assertEqual(self.r["alphaCopiesAfterBack"], [True])


@unittest.skipUnless(harness.skip_reason() is None, harness.skip_reason() or "")
class ServiceInstructionsPromptAc4Refusals(unittest.TestCase):
    """AC-4: refused, never guessed."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("refusals")

    def test_register_preset_throws_and_registers_nothing(self):
        presets = self.r["presets"]
        self.assertEqual(
            presets["missing"], "watt-code: preset slots: section 2 has no order"
        )
        self.assertEqual(
            presets["tooHigh"],
            "watt-code: preset slots: section 1: order must be an integer from 0 to 9999",
        )
        self.assertEqual(
            presets["twice"],
            "watt-code: preset slots: order 200 is used by both section 1 and section 2",
        )
        self.assertEqual(presets["good"], "registered")
        self.assertEqual(presets["ids"], ["p-good", "seat", "watt-code"])

    def test_an_apply_is_refused_on_the_row_and_changes_nothing(self):
        apply = self.r["apply"]
        expected = {
            "empty": [
                {
                    "index": 1,
                    "reason": "missing-order",
                    "detail": "section 2 has no order",
                }
            ],
            "meets": [
                {
                    "index": 2,
                    "reason": "duplicate-order",
                    "detail": "order 150 is used by both section 3 and service alpha/a",
                }
            ],
            "meetsClosed": [
                {
                    "index": 0,
                    "reason": "duplicate-order",
                    "detail": "order 250 is used by both section 1 and service beta/b1",
                }
            ],
            "text": [
                {
                    "index": 0,
                    "reason": "bad-order",
                    "detail": "section 1: order must be an integer from 0 to 9999",
                }
            ],
        }
        for name, issues in expected.items():
            self.assertEqual(
                apply[name], {"ok": False, "error": "invalid", "issues": issues}, name
            )
        self.assertTrue(apply["unchanged"])
        self.assertEqual(apply["slotRecords"], 1)

    def test_a_box_change_is_refused_with_the_fixed_text_even_for_a_closed_service(
        self,
    ):
        box = self.r["box"]
        expected = {
            "closedToAlpha": "order 150 is used by both service alpha/a and service beta/b1",
            "toSlot": "order 900 is used by both section 3 and service beta/b1",
            "tooHigh": "service beta/b1: order must be an integer from 0 to 9999",
            "none": "service beta/b1 has no order",
        }
        for name, message in expected.items():
            self.assertEqual(
                box[name], {"code": "BAD_REQUEST", "message": message}, name
            )
        self.assertEqual(box["sectionRecords"], 1)

    def test_the_service_switch_is_never_refused(self):
        self.assertEqual(self.r["box"]["switches"], [True, True, True, True])

    def test_an_update_that_clashes_or_is_too_large_is_refused(self):
        self.assertEqual(
            self.r["updateClash"],
            {
                "code": "BAD_REQUEST",
                "message": "order 270 is used by both service alpha/a and service beta/b3",
            },
        )
        too_large = self.r["updateTooLarge"]
        self.assertEqual(too_large["code"], "BAD_REQUEST")
        self.assertRegex(
            too_large["message"], r"^the sections have \d+ bytes; the limit is 65536$"
        )
        after = self.r["afterUpdates"]
        # One record more than at creation: the move of alpha/a, nothing from the refused updates.
        self.assertEqual(after["sectionRecords"], 2)
        self.assertEqual(after["step"], after["expected"])

    def test_two_sections_cannot_share_a_default_order(self):
        defaults = self.r["defaults"]
        self.assertEqual(
            defaults["sameAsAlpha"],
            {
                "code": "BAD_REQUEST",
                "message": "order 150 is already the default order of service alpha/a",
            },
        )
        self.assertEqual(
            defaults["sameService"],
            {
                "code": "BAD_REQUEST",
                "message": "order 250 is already the default order of service beta/b1",
            },
        )
        self.assertTrue(defaults["itself"])
        self.assertEqual(defaults["unknownService"]["code"], "BAD_REQUEST")
        self.assertEqual(defaults["b1"], {"order": 250, "include": True})

    def test_a_section_without_a_default_order_is_in_no_new_session(self):
        unset = self.r["unset"]
        self.assertEqual(unset["copy"], ["b1", "b2"])
        self.assertEqual(unset["step"], unset["expected"])

    def test_once_it_has_one_new_sessions_carry_it_and_old_ones_after_update(self):
        done = self.r["set"]
        self.assertEqual(done["newCopy"], ["b1", "b2", "b4"])
        self.assertEqual(done["newStep"], done["expected"])
        self.assertEqual(done["oldCopyBefore"], ["b1", "b2"])
        self.assertEqual(done["oldCopyAfter"], ["b1", "b2", "b4"])
        self.assertEqual(done["oldStep"], done["expected"])

    def test_a_preset_that_clashes_with_a_default_fails_alone(self):
        clash = self.r["presetClash"]
        self.assertEqual(
            clash["get"],
            {
                "ok": False,
                "error": "auto-apply-failed",
                "detail": "order 150 is used by both section 2 and service alpha/a",
            },
        )
        self.assertEqual(clash["step"], clash["expected"])
        self.assertEqual(clash["turnEnds"], ["completed"])


@unittest.skipUnless(harness.skip_reason() is None, harness.skip_reason() or "")
class ServiceInstructionsPromptAc5Restore(unittest.TestCase):
    """AC-5: what is stored brings the same prompt back."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("restore")

    def test_a_section_moved_before_every_slot_is_first(self):
        self.assertEqual(self.r["before"], self.r["expected"])
        self.assertTrue(
            self.r["before"].startswith(
                "\n===== additional section 1: service alpha/a =====\n"
            )
        )

    def test_after_a_restart_the_same_bytes_are_sent(self):
        after = self.r["afterRestart"]
        self.assertTrue(after["get"]["ok"])
        self.assertEqual(
            [slot["order"] for slot in after["get"]["slots"]], [100, 200, 900]
        )
        self.assertEqual(after["step"], self.r["before"])
        self.assertEqual(after["newSystemNodes"], 0)

    def test_a_fork_carries_the_copy(self):
        fork = self.r["fork"]
        self.assertEqual(
            fork["copy"], [["alpha", [["a", 50]]], ["beta", [["b1", 250], ["b2", 260]]]]
        )
        self.assertEqual((fork["recordsBefore"], fork["recordsAfter"]), (2, 2))
        self.assertEqual(fork["step"], self.r["before"])

    def test_a_v1_apply_record_keeps_the_last_sent_prompt_and_says_so(self):
        v1 = self.r["v1"]
        self.assertEqual(
            (v1["get"]["ok"], v1["get"]["error"]), (False, "record-unreadable")
        )
        self.assertEqual(
            v1["get"]["detail"], "the newest prompt slots record has version 1, not 2"
        )
        self.assertEqual(v1["step"], self.r["before"])
        recovered = self.r["v1Recovered"]
        self.assertTrue(recovered["ok"])
        self.assertTrue(recovered["get"])
        self.assertEqual(recovered["step"], recovered["expected"])

    def test_the_records_are_in_the_log_and_not_in_what_the_model_is_sent(self):
        self.assertEqual(
            self.r["logTypes"], ["plugin:watt-code/base-probe", SLOTS, SECTIONS]
        )
        self.assertFalse(self.r["leaked"])
        self.assertEqual(self.r["roles"], ["system", "user"])
        self.assertEqual(self.r["registryVersion"], 9)


if __name__ == "__main__":
    unittest.main()
