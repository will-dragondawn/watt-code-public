"""F3.5 AC-4/AC-5 target-DSH: the conclusion is one turn-level node.

The target's MockAdapter drives a real watt-code agent through execute_code,
a plain reply (steered), an invalid complete and a final complete or give_up.
The recorded session events are assembled by the target's own
ConversationNodeAssembler with every built-in chat Definition plus this
plugin's Definition: as one window, as a window starting at the final result
with the rest paged in, with result meta stripped (a session recorded before
this feature), and live with the final arguments streaming.
"""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f1_env  # noqa: E402

EXPECTED = {
    "complete": {"outcome": "complete", "text": "**Done.** 42"},
    "give_up": {"outcome": "give_up", "text": "Blocked: no access"},
}


def finals(nodes):
    return [node for node in nodes if node["kind"] == "watt-code-final"]


def tool_names(nodes):
    return [node["name"] for node in nodes if node["kind"] == "tool-call"]


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class F35Ac4Ac5TargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runs = {
            "complete": f1_env.run_scenario("f35-complete"),
            "give_up": f1_env.run_scenario("f35-giveup"),
        }

    def test_the_host_marks_only_successful_conclusion_results(self):
        for tool, run in self.runs.items():
            self.assertEqual(run["finalMeta"], {"wattCodeFinal": tool}, tool)
            # The invalid complete ended in an error: no presentation meta.
            self.assertIsNone(run["invalidMeta"], tool)

    def test_steer_continues_the_same_turn_as_a_context_row(self):
        for tool, run in self.runs.items():
            self.assertEqual(run["turns"], 1, tool)
            nodes = run["full"]
            self.assertIn(
                "watt-code-steer",
                [n.get("source") for n in nodes if n["kind"] == "context"],
                tool,
            )
            self.assertEqual([n["kind"] for n in nodes].count("user"), 1, tool)
            self.assertNotIn("steering", [n["kind"] for n in nodes], tool)

    def test_one_settled_turn_level_node_and_no_generic_row_for_it(self):
        for tool, run in self.runs.items():
            for mode in ("full", "paged", "liveEnded"):
                nodes = run[mode]
                found = finals(nodes)
                self.assertEqual(len(found), 1, (tool, mode))
                self.assertEqual(found[0]["groupTree"], "turn", (tool, mode))
                self.assertEqual(found[0]["visibility"], "visible", (tool, mode))
                self.assertTrue(found[0]["settled"], (tool, mode))
                self.assertEqual(
                    {"outcome": found[0]["outcome"], "text": found[0]["text"]},
                    EXPECTED[tool],
                    (tool, mode),
                )
                # Only execute_code and the invalid complete stay generic rows.
                self.assertEqual(
                    tool_names(nodes), ["execute_code", "complete"], (tool, mode)
                )

    def test_a_session_without_result_meta_still_shows_the_conclusion(self):
        for tool, run in self.runs.items():
            nodes = run["legacy"]
            found = finals(nodes)
            self.assertEqual(len(found), 1, tool)
            self.assertTrue(found[0]["settled"], tool)
            self.assertEqual(found[0]["groupTree"], "turn", tool)
            # The unclaimed old result becomes a nameless generic row (R10).
            self.assertEqual(tool_names(nodes), ["execute_code", "complete", ""], tool)

    def test_streaming_arguments_stay_a_generic_row_until_the_call_lands(self):
        for tool, run in self.runs.items():
            nodes = run["streaming"]
            self.assertEqual(finals(nodes), [], tool)
            self.assertEqual(
                tool_names(nodes), ["execute_code", "complete", tool], tool
            )


if __name__ == "__main__":
    unittest.main()
