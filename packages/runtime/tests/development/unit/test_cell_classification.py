"""Cell.run classifies model, third-party, internal and interrupt failures.

The model only ever sees model code frames plus the final exception line; a
project-internal failure becomes an opaque ref whose full chain goes to the
journal; interrupts and SystemExit end the cell without ending the runtime.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

RUNTIME = Path(__file__).resolve().parents[3] / "watt_code_runtime"
sys.path.insert(0, str(RUNTIME))
import cell as cell_module  # noqa: E402
import journal as journal_module  # noqa: E402

RUNTIME_ID = "rt1_00000000-0000-4000-8000-000000000001"
EXECUTION_ID = "ex1_00000000-0000-4000-8000-000000000002"


class CellClassificationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.log_dir = Path(self._tmp.name)
        self.journal = journal_module.Journal(str(self.log_dir), RUNTIME_ID)
        self.addCleanup(self.journal.close)
        self.cell = cell_module.Cell(RUNTIME_ID, self.journal)

    def run_code(self, code: str) -> dict:
        return self.cell.run(code, EXECUTION_ID, 2048)

    def records(self) -> list[dict]:
        path = self.log_dir / journal_module.CURRENT_NAME
        if not path.exists():
            return []
        return [
            json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
        ]

    def internal_records(self) -> list[dict]:
        return [
            record for record in self.records() if record["kind"] == "internal_error"
        ]

    def assert_model_error(self, result: dict) -> str:
        self.assertEqual(result["outcome"]["kind"], "model_error", result)
        text = result["outcome"]["traceback"]
        self.assertIn("Traceback (most recent call last):", text)
        self.assertNotIn(str(RUNTIME), text)
        return text

    def test_ok_result_carries_the_shown_outputs(self):
        result = self.run_code("show_to_llm(42, size=16)")
        self.assertEqual(
            result, {"outputs": [{"text": "🔵 [INFO] 42"}], "outcome": {"kind": "ok"}}
        )

    def test_outputs_before_a_model_error_are_kept(self):
        result = self.run_code("show_to_llm('kept', size=16)\nraise ValueError('boom')")
        self.assertEqual(result["outputs"], [{"text": "🔵 [INFO] kept"}])
        text = self.assert_model_error(result)
        self.assertIn('File "<cell>", line 2', text)
        self.assertIn("ValueError: boom", text)

    def test_syntax_error_reports_line_and_column(self):
        result = self.run_code("def broken(:\n    pass\n")
        text = self.assert_model_error(result)
        self.assertIn("SyntaxError", text)
        self.assertRegex(text, r"line 1, column \d+")

    def test_a_nested_model_function_keeps_only_model_frames(self):
        result = self.run_code(
            "def inner():\n    raise ValueError('inner')\n\ndef outer():\n    inner()\n\nouter()\n"
        )
        text = self.assert_model_error(result)
        self.assertEqual(text.count('File "<cell>"'), 3, text)
        self.assertIn("ValueError: inner", text)

    def test_a_third_party_failure_hides_the_library_frames(self):
        result = self.run_code("import json\njson.loads('{')")
        text = self.assert_model_error(result)
        self.assertIn("JSONDecodeError", text)
        self.assertNotIn("decoder.py", text)
        self.assertIn('File "<cell>"', text)

    def test_an_internal_project_failure_is_opaque_and_logged(self):
        result = self.run_code(
            "import output\noutput.bound_log_message(object(), 'x', True)"
        )
        self.assertEqual(
            result["outcome"],
            {
                "kind": "internal_error",
                "runtimeId": RUNTIME_ID,
                "executionId": EXECUTION_ID,
            },
        )
        self.assertNotIn("traceback", result["outcome"])
        self.assertNotIn("TypeError", json.dumps(result))
        records = self.internal_records()
        self.assertEqual(len(records), 1, records)
        self.assertEqual(records[0]["executionId"], EXECUTION_ID)
        self.assertIn("TypeError", records[0]["text"])
        self.assertIn("output.py", records[0]["text"])

    def test_another_base_exception_counts_as_internal(self):
        result = self.run_code("class Boom(BaseException):\n    pass\n\nraise Boom()")
        self.assertEqual(result["outcome"]["kind"], "internal_error")
        self.assertNotIn("Boom", json.dumps(result))

    def test_model_visible_error_is_the_visible_text(self):
        result = self.run_code(
            "import output\nraise output.ModelVisibleError('say this instead')"
        )
        self.assertEqual(
            result["outcome"], {"kind": "model_error", "traceback": "say this instead"}
        )

    def test_show_to_llm_argument_errors_are_visible(self):
        result = self.run_code("show_to_llm('x')")
        self.assertEqual(result["outcome"]["kind"], "model_error")
        self.assertIn("requires a size", result["outcome"]["traceback"])

    def test_system_exit_ends_the_cell_as_interrupted(self):
        result = self.run_code("import sys\nsys.exit('bye')")
        self.assertEqual(result["outcome"], {"kind": "interrupted"})
        state = self.run_code("show_to_llm(1, size=16)")
        self.assertEqual(state["outcome"]["kind"], "ok")

    def test_keyboard_interrupt_end_as_interrupted(self):
        result = self.run_code("raise KeyboardInterrupt")
        self.assertEqual(result["outcome"], {"kind": "interrupted"})

    def test_an_exception_group_does_not_leak_its_sub_exceptions(self):
        result = self.run_code(
            "raise ExceptionGroup('grouped', [ValueError('secret-one')])"
        )
        text = self.assert_model_error(result)
        self.assertIn("grouped", text)
        self.assertNotIn("secret-one", text)

    def test_a_cause_chain_does_not_leak_the_original_exception(self):
        result = self.run_code(
            "try:\n    1 / 0\nexcept ZeroDivisionError as error:\n    raise ValueError('wrapped') from error\n"
        )
        text = self.assert_model_error(result)
        self.assertIn("ValueError: wrapped", text)
        self.assertNotIn("ZeroDivisionError", text)

    def test_state_persists_and_outputs_reset_between_cells(self):
        self.assertEqual(self.run_code("value = 10")["outputs"], [])
        self.assertEqual(
            self.run_code("show_to_llm(value, size=16)")["outputs"],
            [{"text": "🔵 [INFO] 10"}],
        )
        self.assertEqual(self.run_code("value = value + 1")["outputs"], [])
        self.assertEqual(
            self.run_code("show_to_llm(value, size=16)")["outputs"],
            [{"text": "🔵 [INFO] 11"}],
        )

    def test_an_internal_error_leaves_the_namespace_usable(self):
        self.run_code("marker = 'still here'")
        self.run_code("import output\noutput.bound_log_message(object(), 'x', True)")
        result = self.run_code("show_to_llm(marker, size=32)")
        self.assertEqual(result["outputs"], [{"text": "🔵 [INFO] still here"}])


if __name__ == "__main__":
    unittest.main()
