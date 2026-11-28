"""F6 AC-2 to AC-5 on the target DSH: the real plugins, the target's MockAdapter with scripted usage.

One helper process per scenario (see helpers/f6-target-dsh.mts): swapped-out
content found in the file by the step right after the swap, and again after a
second swap (AC-2); the file put back after it was deleted, after a runtime
change and after an unwritable path (AC-3); where the file is and that no tool
was added (AC-4); the prompt example run as written, and swapped-out text
reaching the model only through show_to_llm (AC-5, invariant 1).
"""

import re
import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f1_env  # noqa: E402

HELPER = HELPERS / "f6-target-dsh.mts"
OLD_MARKS = ("MARK-OLD-USER", "MARK-OLD-CODE", "MARK-OLD-RESULT")
INFO = "🔵 [INFO] "


def run(name: str) -> dict:
    return f1_env.run_scenario(name, helper_source=HELPER, timeout=240)


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class F6Ac2Lookup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("lookup")

    def test_no_file_before_the_first_swap(self):
        r = self.r
        self.assertIsNone(r["beforeAnySwap"])
        self.assertEqual(
            r["atRequest"][:3], [{"firstLine": None, "expected": None}] * 3
        )

    def test_the_file_is_current_when_the_request_after_a_swap_is_made(self):
        r = self.r
        first, second = r["prunes"]
        # Requests 3-6 follow the first swap, request 7 the second.
        for index in (3, 4, 5, 6):
            self.assertEqual(
                r["atRequest"][index]["firstLine"],
                f"swapped-out messages through event {first}",
            )
        self.assertEqual(
            r["atRequest"][7]["firstLine"],
            f"swapped-out messages through event {second}",
        )
        for entry in r["atRequest"][3:]:
            self.assertEqual(entry["firstLine"], entry["expected"])
        self.assertTrue(
            r["shapes"][3][1].startswith(
                "user:[context swapped out: cycles 000000-000001 "
            )
        )
        self.assertEqual(r["oldMarkersInSwapRequest"], [])
        self.assertTrue(r["keptInSwapRequest"])

    def test_that_steps_cell_finds_each_marker_under_its_cycle(self):
        text = self.r["rgResult"]
        self.assertTrue(text.startswith(INFO))
        lines = text[len(INFO) :].split("\n")
        self.assertEqual(lines[-1], "KEPT='' rc=1")
        title = None
        found = {}
        for line in lines[:-1]:
            body = line.split(":", 1)[1]
            match = re.fullmatch(r"===== cycle (\d{6}) =====", body)
            if match:
                title = match.group(1)
            for mark in OLD_MARKS:
                if mark in body:
                    found[mark] = title
        self.assertEqual(
            found,
            {
                "MARK-OLD-USER": "000000",
                "MARK-OLD-CODE": "000001",
                "MARK-OLD-RESULT": "000001",
            },
        )

    def test_the_prompt_example_and_read_file_work_on_the_file(self):
        r = self.r
        # AC-5: the three example lines, run as written, show numbered hits.
        self.assertEqual(
            r["exampleResult"],
            INFO + "4:MARK-OLD-USER: fix the bug, keep tests/legacy/ untouched\n",
        )
        lines = r["readResult"].split("\n")
        # 16 lines: a swapped-out execute_code result opens with its context line.
        self.assertRegex(lines[0], r"/swapped-out\.txt: lines 1-5 of 16$")
        self.assertEqual(
            lines[1], f"1: swapped-out messages through event {r['prunes'][0]}"
        )

    def test_a_second_swap_keeps_both_and_moves_the_first_line(self):
        r = self.r
        self.assertEqual(
            r["finalFirstLine"], f"swapped-out messages through event {r['prunes'][1]}"
        )
        self.assertEqual(
            r["finalTitles"],
            [f"===== cycle {index:06d} =====" for index in (0, 1, 3, 4, 5, 6)],
        )
        self.assertTrue(r["finalHasFirstSwap"])
        self.assertTrue(r["finalHasSecondSwap"])
        self.assertTrue(r["finalEqualsRender"])
        self.assertFalse(r["temporaryLeft"])
        self.assertEqual(r["turnEnds"], ["completed", "completed"])

    def test_the_file_is_outside_the_work_tree_and_no_tool_was_added(self):
        # AC-4.
        r = self.r
        self.assertEqual(r["gitStatus"], "")
        self.assertFalse(r["fileInsideCwd"])
        self.assertEqual(
            r["toolNames"], ["complete", "execute_code", "give_up", "wait"]
        )


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class F6Ac3Repair(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("repair")

    def test_a_deleted_file_is_back_after_one_step(self):
        self.assertTrue(self.r["written"])
        self.assertTrue(self.r["afterDelete"])

    def test_a_new_runtime_gets_the_file_and_its_name_points_at_it(self):
        r = self.r
        self.assertIsNone(r["newRuntimeBeforeStep"])
        self.assertTrue(r["newRuntimeFile"])
        self.assertEqual(r["newRuntimeName"], f"{INFO}{r['newRuntimePath']}|True")

    def test_an_unwritable_path_costs_one_launcher_line_and_no_request(self):
        r = self.r
        self.assertEqual(r["blockedRequests"], 1)
        self.assertFalse(r["launcherHadItBefore"])
        self.assertRegex(r["blockedLauncher"], r"\Aswapped-out\.txt: [^\n]+\n\Z")
        self.assertTrue(r["afterUnblock"])
        # None of this was a new swap.
        self.assertEqual((r["prunes"], r["prunesAtEnd"]), (1, 1))
        self.assertEqual(r["turnEnds"], ["completed"] * 6)


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class F6Ac5SingleExit(unittest.TestCase):
    """Invariant 1: swapped-out text enters the model's context through show_to_llm only."""

    @classmethod
    def setUpClass(cls):
        cls.r = run("exit")

    def test_steps_that_do_not_read_the_file_never_carry_the_text(self):
        r = self.r
        self.assertTrue(r["inFirstRequest"])
        self.assertTrue(r["inFile"])
        self.assertEqual(r["withoutReading"], [False, False, False])

    def test_shown_text_is_in_that_one_result_and_within_the_size(self):
        r = self.r
        self.assertEqual(r["carriers"], ["tool"])
        self.assertFalse(r["inToolsOrSystem"])
        body = r["shown"][len(INFO) :]
        # size=64: 64 bytes of the text, then the fixed note. The text runs to
        # the end of the file, so it holds the runtime notice too; the byte total
        # follows the fixed notice wording (runtime-quick-bind R7 shortened the
        # first-binding sentence by 52 bytes: no previous runtime is claimed; the
        # context line of the swapped-out execute_code result adds 59).
        self.assertEqual(
            body,
            ("UNIQ-7f3a9c " + "filler " * 200)[:64]
            + "\n[truncated by show_to_llm: 64 of 1874 bytes]",
        )


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class F6Ac4Ac5NoFile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("nofile")

    def test_the_only_new_public_name_is_swapped_out(self):
        # `svc` came later, with service-use; `svc_bg` with service-background-calls;
        # `SESSION_ID` with service-relay (set by the first execute).
        self.assertEqual(
            self.r["names"],
            INFO
            + "['SESSION_ID', 'SWAPPED_OUT', 'edit_file', 'image_to_llm', 'jobs', 'read_file', 'sh', 'sh_bg', "
            "'show_to_llm', 'svc', 'svc_bg', 'write_file']",
        )

    def test_the_example_shows_rgs_error_when_there_is_no_file_yet(self):
        r = self.r
        self.assertIsNone(r["file"])
        self.assertEqual(len(r["example"].split("\n")), 3)
        self.assertTrue(r["exampleResult"].startswith(f"{INFO}rg: {r['path']}: "))
        self.assertIn("No such file or directory", r["exampleResult"])
