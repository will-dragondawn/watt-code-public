"""F2 AC-1 unit: sh returns a real CompletedProcess and nothing reaches the model unasked."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402


class F2Ac1ShResultUnit(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="f2-ac1-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.journal = f2_shell.MemoryJournal()
        self.server = f2_shell.server(self.root, self.journal)
        self.sh = self.server.cell.namespace["sh"]

    def test_success_is_a_real_completed_process(self):
        result = self.sh("echo out; echo err >&2")
        self.assertIs(type(result), subprocess.CompletedProcess)
        self.assertEqual(result.args, "echo out; echo err >&2")
        self.assertEqual(
            (result.returncode, result.stdout, result.stderr), (0, "out\n", "err\n")
        )

    def test_nonzero_and_missing_commands_return_instead_of_raising(self):
        self.assertEqual(self.sh("exit 7").returncode, 7)
        missing = self.sh("definitely-not-a-command-f2")
        self.assertEqual(missing.returncode, 127)
        self.assertIn("not found", missing.stderr)

    def test_pipes_and_redirection_are_shell_semantics(self):
        result = self.sh(
            "printf 'b\\na\\n' | sort > sorted.txt; cat sorted.txt; cat missing 2>/dev/null; echo rc=$?"
        )
        self.assertEqual(result.stdout, "a\nb\nrc=1\n")

    def test_invalid_utf8_is_replaced(self):
        result = self.sh("printf 'ok\\377\\n'; printf '\\376' >&2")
        self.assertEqual(result.stdout, "ok�\n")
        self.assertEqual(result.stderr, "�")

    def test_large_output_on_both_pipes_does_not_deadlock(self):
        result = self.sh(
            "head -c 3000000 /dev/zero | tr '\\0' a; head -c 3000000 /dev/zero | tr '\\0' b >&2",
            timeout=60,
        )
        self.assertEqual((len(result.stdout), len(result.stderr)), (3000000, 3000000))
        self.assertEqual(set(result.stdout + result.stderr), {"a", "b"})

    def test_output_stays_in_the_variable_unless_shown(self):
        result = f2_shell.run(self.server, 'r = sh("echo f2-secret-marker")')
        self.assertEqual(result, {"outputs": [], "outcome": {"kind": "ok"}})
        self.assertNotIn("f2-secret-marker", json.dumps(result))
        self.assertEqual(self.server.cell.namespace["r"].stdout, "f2-secret-marker\n")

    def test_explicit_exit_is_still_capped(self):
        result = f2_shell.run(
            self.server,
            "show_to_llm(sh(\"head -c 10000 /dev/zero | tr '\\\\0' x\").stdout, size=100000)",
        )
        (output,) = result["outputs"]
        self.assertLessEqual(len(output["text"].encode("utf-8")), 2048)
        self.assertIn("truncated", output["text"])

    def test_an_sdk_fault_gives_only_a_ref(self):
        original = f2_shell.shell.selectors.DefaultSelector
        f2_shell.shell.selectors.DefaultSelector = None  # fails inside shell.py
        self.addCleanup(setattr, f2_shell.shell.selectors, "DefaultSelector", original)
        result = f2_shell.run(self.server, 'sh("echo f2-hidden")')
        outcome = result["outcome"]
        self.assertEqual(outcome["kind"], "internal_error")
        self.assertEqual(set(outcome), {"kind", "runtimeId", "executionId"})
        self.assertNotIn("Traceback", json.dumps(result))
        logged = [
            text for kind, text, _ in self.journal.records if kind == "internal_error"
        ]
        self.assertTrue(logged and "shell.py" in logged[-1])


if __name__ == "__main__":
    unittest.main()
