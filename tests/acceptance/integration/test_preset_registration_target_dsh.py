"""preset-registration AC-1..AC-4 on the target DSH: presets registered through the host.

Test plugins call ctx.wattCodeRuntime.registerPreset the way Chat Hall will
(helpers/prr-target-dsh.mts). The broken case loads the built host from a copy
without the preset plugin next to it, so the product needs no test hook.
"""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f1_env  # noqa: E402

HELPER = HELPERS / "prr-target-dsh.mts"
TOOLS = ["complete", "execute_code", "give_up", "wait"]


def run(name: str) -> dict:
    return f1_env.run_scenario(name, helper_source=HELPER, timeout=180)


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac1Registered(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac1")

    def test_the_preset_is_listed_and_not_broken(self):
        self.assertEqual(self.r["ids"], ["alpha", "watt-code"])
        self.assertEqual(self.r["listed"], {"id": "alpha", "name": "Preset alpha"})

    def test_its_only_plugin_is_watt_code_with_old_home_and_slots(self):
        self.assertEqual(
            self.r["plugins"],
            [
                {
                    "id": "watt-code-plugin",
                    "name": self.r["presetPlugin"],
                    "config": {
                        "oldHome": self.r["oldHome"],
                        "slots": [
                            {
                                "kind": "text",
                                "text": "ALPHA-SLOT: review the parser.",
                                "order": 100,
                            }
                        ],
                    },
                }
            ],
        )

    def test_a_session_is_a_watt_code_session_with_the_slot(self):
        self.assertEqual(self.r["tools"], TOOLS)
        self.assertTrue(self.r["system"].startswith("# COMMAND CENTER\n"))
        self.assertTrue(
            self.r["system"].endswith(
                "\n===== additional section 1: text =====\nALPHA-SLOT: review the parser.\n"
            )
        )
        self.assertEqual(self.r["runtimes"], ["in-use"])
        self.assertTrue(self.r["bound"])


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac2Refused(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac2")

    def test_bad_shapes_and_an_empty_name_are_refused_and_change_nothing(self):
        self.assertEqual(
            self.r["refused"],
            {
                "unknownKind": "prompt slots: slot kind is unknown",
                "extraKey": 'prompt slots: text slot has an unknown key "extra"',
                "emptyName": "watt-code: preset name must be a non-empty string",
            },
        )
        self.assertEqual(self.r["afterRefused"], self.r["before"])

    def test_the_profiles_id_raises_the_dsh_duplicate_error_and_stays_intact(self):
        self.assertEqual(self.r["duplicate"], "Duplicate agent preset: watt-code")
        self.assertNotIn("broken", self.r["wattCode"])
        self.assertEqual(
            self.r["wattDocument"][0]["config"], {"oldHome": str(f1_env.OLD_DSH_HOME)}
        )
        self.assertTrue(self.r["wattWorks"])

    def test_a_missing_plugin_entry_raises_dshs_reason_and_leaves_no_preset(self):
        self.assertRegex(
            self.r["broken"],
            r"^watt-code-plugin \(.*/dsh-preset-plugin/index\.js\): never started$",
        )
        self.assertEqual(self.r["brokenIds"], ["watt-code"])


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac3Replace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac3")

    def test_new_sessions_use_the_new_slot_and_an_open_one_keeps_its_prompt(self):
        self.assertTrue(self.r["oldHasFirst"])
        self.assertTrue(self.r["freshHasSecond"])
        self.assertTrue(self.r["oldUnchanged"])

    def test_the_first_registrations_dispose_leaves_the_second(self):
        self.assertEqual(self.r["afterFirstDispose"], ["alpha", "watt-code"])

    def test_register_unregister_register_at_once_leaves_the_last(self):
        self.assertEqual(self.r["settled"], ["fulfilled"] * 3)
        self.assertEqual(
            self.r["lastSlots"], [{"kind": "text", "text": "FOURTH-SLOT", "order": 100}]
        )
        self.assertEqual(self.r["alphaRows"], 1)
        self.assertEqual(self.r["table"], ["alpha"])
        self.assertEqual(self.r["afterStaleDispose"], ["alpha", "watt-code"])
        self.assertEqual(self.r["afterLiveDispose"], ["watt-code"])


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class Ac4Unregister(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac4")

    def test_the_returned_function_removes_it(self):
        self.assertEqual(self.r["registered"], ["alpha", "watt-code"])
        self.assertEqual(self.r["afterDispose"], ["watt-code"])

    def test_unloading_the_calling_plugin_removes_it(self):
        self.assertEqual(self.r["withPlugin"], ["beta", "watt-code"])
        self.assertEqual(self.r["afterUnload"], ["watt-code"])

    def test_a_reloaded_registry_gets_it_back_from_the_reloaded_caller(self):
        self.assertEqual(self.r["beforeReload"], ["gamma", "watt-code"])
        self.assertEqual(self.r["afterReload"], ["gamma", "watt-code"])
        self.assertEqual(self.r["applies"], 3)


if __name__ == "__main__":
    unittest.main()
