"""F1 budget unit tests, kept on the F1.5 cell API.

F1.5 changes two F1 behaviors deliberately: `Cell.run(code, execution_id)`
returns a classified CellResult, and a model-code exception is visible to the
model (only its own frames). The per-message budget and label rules are
unchanged, so those assertions stay verbatim; the error assertions now read the
outcome instead of expecting silence.
"""

import sys
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
RUNTIME = ROOT / "packages" / "runtime" / "watt_code_runtime"

sys.path.insert(0, str(RUNTIME))
import cell as f1_cell  # noqa: E402

RUNTIME_ID = "rt1_12345678-1234-4123-8123-123456789abc"
EXECUTION_ID = "ex1_87654321-4321-4123-8123-123456789abc"


class SilentJournal:
    """Cell only writes to the journal for internal errors."""

    def write(self, _kind: str, _text: str, _execution_id: str | None) -> None:
        return


class ShowToLlmUnit(unittest.TestCase):
    def run_cell(self, code: str) -> dict:
        return f1_cell.Cell(RUNTIME_ID, SilentJournal()).run(code, EXECUTION_ID, 2048)

    def outputs(self, code: str) -> list[str]:
        return [item["text"] for item in self.run_cell(code)["outputs"]]

    def test_labels_are_the_old_watt_labels(self):
        for level, label in (
            ("debug", "⚪ [DEBUG] "),
            ("info", "🔵 [INFO] "),
            ("warn", "🟠 [WARN] "),
            ("error", "🔴 [ERROR] "),
        ):
            outputs = self.outputs(f'show_to_llm("x", size=16, level="{level}")')
            self.assertEqual(outputs, [label + "x"])

    def test_default_level_is_info_and_strings_render_verbatim(self):
        self.assertEqual(
            self.outputs('show_to_llm("a\\nb", size=16)'), ["🔵 [INFO] a\nb"]
        )

    def test_non_strings_use_repr(self):
        self.assertEqual(self.outputs("show_to_llm(42, size=16)"), ["🔵 [INFO] 42"])
        self.assertEqual(
            self.outputs("show_to_llm({'k': [1, 2]}, size=64)"),
            ["🔵 [INFO] {'k': [1, 2]}"],
        )

    def test_size_is_required_positive_integer(self):
        for code in (
            "show_to_llm('x')",
            "show_to_llm('x', size=True)",
            "show_to_llm('x', size=0)",
            "show_to_llm('x', size=-3)",
            "show_to_llm('x', size=1.5)",
            "show_to_llm('x', size=1, level='trace')",
        ):
            result = self.run_cell(code)
            self.assertEqual(result["outputs"], [], code)
            self.assertEqual(result["outcome"]["kind"], "model_error", code)

    def test_size_clamps_to_the_system_cap(self):
        outputs = self.outputs("show_to_llm('X' * 5000, size=10**9)")
        self.assertEqual(len(outputs), 1)
        self.assertLessEqual(len(outputs[0].encode("utf-8")), 2048)
        self.assertTrue(
            outputs[0].endswith("\n[truncated by show_to_llm: 1989 of 5000 bytes]")
        )

    def test_small_size_truncates_on_a_character_boundary_with_marker(self):
        outputs = self.outputs("show_to_llm('é' * 100, size=120)")
        self.assertEqual(len(outputs), 1)
        body = outputs[0][len("🔵 [INFO] ") :]
        self.assertEqual(
            body, "é" * 60 + "\n[truncated by show_to_llm: 120 of 200 bytes]"
        )

    def test_a_small_size_shows_that_many_bytes_and_then_the_note(self):
        self.assertEqual(
            self.outputs("show_to_llm('a' * 100, size=30)"),
            ["🔵 [INFO] " + "a" * 30 + "\n[truncated by show_to_llm: 30 of 100 bytes]"],
        )

    def test_print_and_expression_values_never_reach_the_output(self):
        outputs = self.outputs(
            "print('53')\na = 2 * 21\nshow_to_llm(a, size=128, level='warn')"
        )
        self.assertEqual(outputs, ["🟠 [WARN] 42"])

    def test_python_errors_keep_outputs_and_become_model_errors(self):
        result = self.run_cell("show_to_llm('kept', size=16)\nraise ValueError('boom')")
        self.assertEqual(
            [item["text"] for item in result["outputs"]], ["🔵 [INFO] kept"]
        )
        self.assertEqual(result["outcome"]["kind"], "model_error")
        self.assertIn("ValueError: boom", result["outcome"]["traceback"])

    def test_state_persists_across_cells_and_outputs_reset_per_cell(self):
        cell = f1_cell.Cell(RUNTIME_ID, SilentJournal())
        self.assertEqual(cell.run("value = 10", EXECUTION_ID, 2048)["outputs"], [])
        self.assertEqual(
            [
                item["text"]
                for item in cell.run("show_to_llm(value, size=16)", EXECUTION_ID, 2048)[
                    "outputs"
                ]
            ],
            ["🔵 [INFO] 10"],
        )
        self.assertEqual(
            cell.run("def add(n):\n    return n + value\nadd(5)", EXECUTION_ID, 2048)[
                "outputs"
            ],
            [],
        )
        self.assertEqual(
            [
                item["text"]
                for item in cell.run(
                    "show_to_llm(add(5), size=16)", EXECUTION_ID, 2048
                )["outputs"]
            ],
            ["🔵 [INFO] 15"],
        )
        self.assertEqual(
            [
                item["text"]
                for item in cell.run(
                    "show_to_llm(add(6), size=16)", EXECUTION_ID, 2048
                )["outputs"]
            ],
            ["🔵 [INFO] 16"],
        )

    def test_no_cumulative_budget_across_show_calls(self):
        outputs = self.outputs(
            "for _ in range(3):\n    show_to_llm('y' * 100, size=100)"
        )
        self.assertEqual(len(outputs), 3)
        self.assertTrue(all(len(line.encode("utf-8")) <= 112 for line in outputs))


FIRST = "ex1_11111111-1111-4111-8111-111111111111"
SECOND = "ex1_22222222-2222-4222-8222-222222222222"


class ShowToLlmAttributionUnit(unittest.TestCase):
    """A show_to_llm line lands only in the cell whose own flow made it."""

    def setUp(self):
        self.cell = f1_cell.Cell(RUNTIME_ID, SilentJournal())

    def texts(self, result: dict) -> list[str]:
        return [item["text"] for item in result["outputs"]]

    def test_an_alias_from_an_earlier_cell_writes_to_the_cell_calling_it(self):
        self.cell.run("emit = show_to_llm", FIRST, 2048)
        result = self.cell.run(
            'emit("via alias", size=50)\nshow_to_llm("direct", size=50)', SECOND, 2048
        )
        self.assertEqual(
            self.texts(result), ["🔵 [INFO] via alias", "🔵 [INFO] direct"]
        )

    def test_calls_from_a_thread_are_dropped(self):
        # Threads are unsupported (the prompt says so); losing the line is accepted.
        code = (
            "import threading\n"
            "t = threading.Thread(target=lambda: show_to_llm('from thread', size=50))\n"
            "t.start(); t.join()\n"
            "show_to_llm('main', size=50)"
        )
        self.assertEqual(
            self.texts(self.cell.run(code, FIRST, 2048)), ["🔵 [INFO] main"]
        )

    def test_a_late_thread_never_lands_in_a_later_cell(self):
        self.cell.run(
            "import threading\n"
            "go, done = threading.Event(), threading.Event()\n"
            "def late():\n"
            "    go.wait(); show_to_llm('late line', size=50); done.set()\n"
            "threading.Thread(target=late, daemon=True).start()",
            FIRST,
            2048,
        )
        result = self.cell.run(
            "go.set(); done.wait(5)\nshow_to_llm('second', size=50)", SECOND, 2048
        )
        self.assertEqual(self.texts(result), ["🔵 [INFO] second"])

    def test_each_cell_starts_with_no_outputs_and_a_restored_name(self):
        self.cell.run('show_to_llm("first", size=50)\ndel show_to_llm', FIRST, 2048)
        result = self.cell.run('show_to_llm("second", size=50)', SECOND, 2048)
        self.assertEqual(self.texts(result), ["🔵 [INFO] second"])


if __name__ == "__main__":
    unittest.main()
