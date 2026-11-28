"""service-instructions AC-3, AC-4, AC-6 on the target DSH: the test service and the probe hand out instructions; scan to call, updates, and what the model can see."""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_host_services_target_dsh as harness  # noqa: E402

ANSWERED = "\N{LARGE BLUE CIRCLE} [INFO] ['Answer', True]"
BAD_ID = "instructions: section 1: id must match [a-z][a-z0-9-]* and have at most 64 characters"
MARKER = "ZEBRA-MARKER-7731"


def rules(text: str) -> dict:
    return {"sections": [{"id": "rules", "title": "Rules", "text": text}]}


@unittest.skipUnless(harness.skip_reason() is None, harness.skip_reason() or "")
class ServiceInstructionsAc3Validate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = harness.run("si_validate")

    def test_a_refused_value_is_reported_and_the_service_works(self):
        refused = self.r["refused"]
        self.assertEqual(refused["instructions"], {"error": "instructions: unsupported version 2"})  # fmt: skip
        self.assertTrue(refused["scan"]["ok"])
        self.assertEqual(refused["scan"]["functions"], 5)
        self.assertEqual(self.r["refusedManifest"], ["reader"])
        self.assertEqual(self.r["refusedCall"], ["ok", ANSWERED])

    def test_three_sections_are_kept_in_the_services_order(self):
        accepted = self.r["accepted"]
        self.assertEqual(accepted["instructions"], accepted["expected"])
        self.assertEqual(
            [section["id"] for section in accepted["instructions"]["sections"]],
            ["zulu", "alpha", "mike-2"],
        )
        # R3: the digest is the one of the refused scan, and the runtime is not out of date.
        self.assertEqual(accepted["scan"]["digest"], self.r["refused"]["scan"]["digest"])  # fmt: skip
        self.assertEqual(self.r["acceptedStale"], [])
        self.assertEqual(self.r["acceptedCall"], ["ok", ANSWERED])

    def test_an_empty_list_and_no_key(self):
        self.assertEqual(self.r["empty"], {"sections": []})
        self.assertIsNone(self.r["noKey"])

    def test_a_host_service_hands_them_out_with_its_offer(self):
        host = self.r["host"]
        self.assertEqual((host["kind"], host["scan"]["ok"], host["scan"]["functions"]), ("host", True, 2))  # fmt: skip
        self.assertEqual(
            host["instructions"],
            {"sections": [{"id": "rules", "title": "Probe rules", "text": "- call echo\n- then count"}]},
        )  # fmt: skip
        self.assertIsNone(self.r["hostWithout"])

    def test_a_host_services_refused_sections_leave_it_callable(self):
        refused = self.r["hostRefused"]
        self.assertEqual(refused["instructions"], {"error": BAD_ID})
        self.assertTrue(refused["scanOk"])
        self.assertTrue(refused["digestSame"])
        self.assertEqual(self.r["hostCall"], ["ok", "\N{LARGE BLUE CIRCLE} [INFO] still works"])  # fmt: skip


@unittest.skipUnless(harness.skip_reason() is None, harness.skip_reason() or "")
class ServiceInstructionsAc4Update(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = harness.run("si_update")

    def test_refresh_reads_changed_text_without_touching_the_contract(self):
        self.assertEqual(self.r["first"], rules("first text"))
        # A Refresh that finds nothing new tells the panel nothing.
        self.assertEqual(self.r["unchangedPoked"], 0)
        refreshed = self.r["refreshed"]
        self.assertEqual(refreshed["instructions"], rules("second text"))
        self.assertTrue(refreshed["digestSame"])
        self.assertEqual(refreshed["stale"], [])
        # R5: changed instructions alone make the panel read the list again.
        self.assertEqual(refreshed["poked"], 1)

    def test_a_new_runtimes_scan_reads_them_too(self):
        new = self.r["onNewRuntime"]
        self.assertEqual(new["instructions"], rules("third text"))
        self.assertTrue(new["poked"])
        self.assertEqual(new["stale"], [])
        self.assertEqual(new["call"], ["ok", ANSWERED])

    def test_an_unreachable_service_keeps_the_last_instructions(self):
        gone = self.r["gone"]
        self.assertFalse(gone["scan"]["ok"])
        self.assertTrue(gone["scan"]["error"].startswith("cannot read the service"), gone["scan"]["error"])  # fmt: skip
        self.assertTrue(gone["scan"]["digestSame"])
        self.assertEqual(gone["instructions"], rules("third text"))

    def test_an_unusable_function_list_still_updates_them(self):
        unusable = self.r["unusable"]
        self.assertFalse(unusable["scan"]["ok"])
        self.assertEqual(unusable["scan"]["digest"], "0" * 64)
        self.assertIn('type "Answer" is defined differently', unusable["scan"]["error"])
        self.assertEqual(unusable["instructions"], rules("fourth text"))


@unittest.skipUnless(harness.skip_reason() is None, harness.skip_reason() or "")
class ServiceInstructionsAc6Hidden(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = harness.run("si_hidden")

    def test_the_two_scans_differ_only_in_the_instructions(self):
        self.assertIsNone(self.r["without"]["instructions"])
        self.assertIn(MARKER, self.r["with"]["instructions"]["sections"][0]["text"])
        self.assertTrue(self.r["with"]["digestSame"])
        self.assertTrue(self.r["markerIn"]["listing"])

    def test_the_generated_package_is_the_same_text(self):
        files = self.r["with"]["files"]
        self.assertEqual(files, self.r["without"]["files"])
        self.assertEqual([name.rpartition("/")[2] for name in files], ["catalog.json", "__init__.py"])  # fmt: skip
        self.assertTrue(self.r["same"]["tree"])
        self.assertTrue(self.r["same"]["manifest"])

    def test_svc_help_is_the_same_text_at_every_level(self):
        self.assertEqual(len(self.r["without"]["help"]), 1)
        text = self.r["without"]["help"][0]
        # Six help forms and two docstrings were shown, each non-trivial at the top levels.
        self.assertEqual(text.count("\n=====\n"), 7)
        self.assertIn("# svc.reader", text)
        self.assertTrue(self.r["same"]["help"])
        self.assertEqual(self.r["newRuntimeHelp"], ["ok", text])

    def test_the_request_to_the_model_is_the_same(self):
        self.assertEqual((self.r["without"]["requests"], self.r["with"]["requests"]), (2, 2))  # fmt: skip
        self.assertGreater(self.r["same"]["systemLength"], 1000)
        self.assertTrue(self.r["same"]["system"])
        self.assertTrue(self.r["same"]["toolDefinitions"])

    def test_the_text_is_nowhere_the_model_or_a_runtime_reads(self):
        for place in ("tree", "manifests", "requests", "help", "serviceRoot"):
            with self.subTest(place=place):
                self.assertFalse(self.r["markerIn"][place])


if __name__ == "__main__":
    unittest.main()
