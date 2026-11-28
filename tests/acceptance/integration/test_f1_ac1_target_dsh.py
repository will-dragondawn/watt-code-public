"""AC-1 target-DSH: the next model request sees exactly the explicit output.

Drives the real target packages (preset registry, native executor, subprocess
seam) with the target's MockAdapter and this project's built plugin. Asserts the
exact tool result, the three-tool surface with frozen descriptions/schemas, and
that the system prompt promises nothing the feature does not implement.
"""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f1_env  # noqa: E402


@unittest.skipUnless(f1_env.skip_reason() is None, f1_env.skip_reason() or "")
class F1Ac1TargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = f1_env.run_scenario("ac1")

    def test_exactly_the_preset_tools(self):
        # F2.5 adds wait (background jobs); still nothing from the deployment.
        self.assertEqual(
            self.result["toolNames"], ["complete", "execute_code", "give_up", "wait"]
        )

    def test_frozen_tool_descriptions_and_schemas(self):
        tools = {tool["name"]: tool for tool in self.result["tools"]}
        self.assertEqual(
            tools["execute_code"]["description"],
            "Execute Python code in a persistent runtime. Variables remain available across calls while the runtime is alive, "
            "and an explicit runtime notice says when they were lost. Only output explicitly written through show_to_llm is "
            "returned; print output, stdout, stderr and expression values are not returned; an uncaught exception from "
            "your code is returned as its traceback.",
        )
        self.assertEqual(
            tools["complete"]["description"],
            # small-ui-and-complete R3: what the preceding ordinary message said is not repeated.
            "Finish the turn successfully. Call this only when the task is complete; "
            "an ordinary assistant message does not finish the turn. If your ordinary message just before "
            "this call already gave some or all of the answer, do not repeat it here.",
        )
        self.assertEqual(
            # A plain string: "" is a valid content (nothing left to add).
            tools["complete"]["parameters"]["properties"]["content"],
            {
                "type": "string",
                "description": "The part of the final answer your ordinary message just before this call has not already given, "
                'not a progress update or a promise of future work. Pass "" when that message already said everything.',
            },
        )
        self.assertEqual(
            tools["give_up"]["description"],
            "Finish the turn when you cannot complete the task. Explain what prevented completion without fabricating a result.",
        )
        self.assertEqual(
            tools["execute_code"]["parameters"],
            {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "The Python code to execute. Use show_to_llm(value, size=<bytes>) to display information you need to read.",
                    }
                },
                "required": ["code"],
                "additionalProperties": False,
            },
        )
        self.assertEqual(tools["complete"]["parameters"]["required"], ["content"])
        self.assertEqual(tools["give_up"]["parameters"]["required"], ["preamble"])

    def test_next_request_has_only_the_explicit_output(self):
        # The cell also prints: the explicit output, then the fixed hint (system-prompt R5).
        shown, hint = self.result["toolResult"].split("\n")
        self.assertEqual(shown, "🟠 [WARN] 42")
        self.assertTrue(hint.startswith("print(), help() and a bare expression"))
        self.assertEqual(self.result["toolResultCount"], 1)
        self.assertNotIn("53", self.result["toolResult"])

    def test_system_prompt_promises_only_implemented_capabilities(self):
        prompt = self.result["system"]
        self.assertIn("show_to_llm", prompt)
        self.assertIn("complete", prompt)
        self.assertIn("give_up", prompt)
        for absent in ("SDK", "Jupyter", "handle", "history", "tool discovery"):
            self.assertNotIn(absent, prompt)

    def test_complete_concludes_the_turn(self):
        self.assertEqual(self.result["requests"], 2)
        self.assertEqual(self.result["turnEnds"], [{"kind": "completed"}])


if __name__ == "__main__":
    unittest.main()
