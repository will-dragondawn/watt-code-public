"""AC-4 entry acceptance: the single entry selects unit tests by default, adds
integration files only through an explicit tag, treats a missing dependency
skip as a pass, and refuses a convention problem before any test runs."""

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

REPO_ROOT = Path(__file__).resolve().parents[3]
ENTRY = REPO_ROOT / "scripts" / "test.py"

UNIT_SAMPLE = """import unittest

PARALLEL = True


class UnitSample(unittest.TestCase):
    def test_unit_runs(self):
        self.assertTrue(True)
"""

DEVELOPMENT_SAMPLE = """import unittest

PARALLEL = True


class DevelopmentSample(unittest.TestCase):
    def test_development_runs(self):
        self.assertTrue(True)
"""

INTEGRATION_SAMPLE = """import os
import unittest

PARALLEL = True
REQUIRES = "target-dsh"


class IntegrationSample(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("WATT_CODE_TARGET_DSH"), "WATT_CODE_TARGET_DSH not set")
    def test_needs_target_dsh(self):
        self.assertTrue(True)
"""

MISPLACED_SAMPLE = "PARALLEL = True\n"

FAILING_SAMPLE = """import unittest

SERIAL_REASON = "sample of a serial file"


class FailingSample(unittest.TestCase):
    def test_fails(self):
        self.assertEqual("left-marker", "right-marker")
"""

NON_UTF8_SAMPLE = """import sys
import unittest

PARALLEL = True


class NonUtf8Sample(unittest.TestCase):
    def test_prints_a_byte_that_is_not_utf8(self):
        sys.stdout.buffer.write(b"\\xff")
        sys.stdout.flush()
"""

LEAKING_SAMPLE = """import os
import tempfile
import unittest

PARALLEL = True


class LeakingSample(unittest.TestCase):
    def test_leaves_a_directory(self):
        self.assertTrue(tempfile.mkdtemp(prefix="leak-sample-").startswith(os.environ["TMPDIR"]))
"""

TIDY_SAMPLE = """import tempfile
import unittest

PARALLEL = True


class TidySample(unittest.TestCase):
    def test_removes_its_directory(self):
        with tempfile.TemporaryDirectory(prefix="tidy-sample-"):
            pass
"""

SELF_REMOVING_SAMPLE = """import os
import shutil
import unittest

PARALLEL = True


class SelfRemovingSample(unittest.TestCase):
    def test_removes_its_whole_tmpdir(self):
        shutil.rmtree(os.environ["TMPDIR"])
"""

LATER_SERIAL_SAMPLE = """import unittest

SERIAL_REASON = "runs after the parallel files"


class LaterSerialSample(unittest.TestCase):
    def test_still_runs(self):
        self.assertTrue(True)
"""

READ_ONLY_SAMPLE = """import os
import unittest
from pathlib import Path

PARALLEL = True


class ReadOnlySample(unittest.TestCase):
    def test_leaves_directories_it_cannot_write(self):
        tmpdir = Path(os.environ["TMPDIR"])
        (Path(__file__).parent / "tmpdir.txt").write_text(str(tmpdir))
        read_only = tmpdir / "read-only"
        read_only.mkdir()
        (read_only / "kept.txt").write_text("x")
        read_only.chmod(0o555)
        closed = tmpdir / "closed"
        closed.mkdir()
        (closed / "kept.txt").write_text("x")
        closed.chmod(0o000)
"""


def _write(root: Path, relative: str, body: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def _make_tree(root: Path) -> None:
    _write(root, "tests/acceptance/unit/test_unit_sample.py", UNIT_SAMPLE)
    _write(
        root,
        "packages/demo/tests/development/unit/test_development_sample.py",
        DEVELOPMENT_SAMPLE,
    )
    _write(
        root,
        "tests/acceptance/integration/test_integration_sample.py",
        INTEGRATION_SAMPLE,
    )


def _entry_module():
    spec = importlib.util.spec_from_file_location("watt_code_test_entry", ENTRY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ENTRY_MODULE = _entry_module()


def _list_files(
    root: Path, *tags: str, skip_unit: bool = False
) -> tuple[int, set[str]]:
    arguments = ["--root", str(root), "--list-files"]
    for tag in tags:
        arguments.extend(["--tag", tag])
    if skip_unit:
        arguments.append("--skip-unit")
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = ENTRY_MODULE.main(arguments)
    return code, set(buffer.getvalue().split())


def _run(
    root: Path, *arguments: str, target_dsh: bool = False
) -> subprocess.CompletedProcess[str]:
    environment = dict(os.environ)
    environment.pop("WATT_CODE_TARGET_DSH", None)
    if target_dsh:
        environment["WATT_CODE_TARGET_DSH"] = "1"
    return subprocess.run(
        [sys.executable, str(ENTRY), "--root", str(root), *arguments],
        cwd=root,
        capture_output=True,
        text=True,
        env=environment,
    )


class EntrySelectionTest(unittest.TestCase):
    def test_f1_ac4_default_selection_is_unit_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            code, selected = _list_files(root)
            self.assertEqual(code, 0)
            self.assertEqual(
                selected,
                {
                    "packages/demo/tests/development/unit/test_development_sample.py",
                    "tests/acceptance/unit/test_unit_sample.py",
                },
            )

    def test_f1_ac4_target_dsh_tag_adds_integration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            code, selected = _list_files(root, "target-dsh")
            self.assertEqual(code, 0)
            self.assertEqual(
                selected,
                {
                    "packages/demo/tests/development/unit/test_development_sample.py",
                    "tests/acceptance/integration/test_integration_sample.py",
                    "tests/acceptance/unit/test_unit_sample.py",
                },
            )

    def test_relay_slow_tag_needs_the_owner_variable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            for tags in (("relay-slow",), ("target-dsh", "relay-slow")):
                arguments = [a for tag in tags for a in ("--tag", tag)]
                refused = _run(root, *arguments, "--list-files")
                self.assertEqual(refused.returncode, 2, tags)
                self.assertIn("WATT_CODE_RUN_RELAY_SLOW=1", refused.stderr)
                self.assertEqual(refused.stdout, "")
            environment = {**os.environ, "WATT_CODE_RUN_RELAY_SLOW": "1"}
            allowed = subprocess.run(
                [
                    sys.executable,
                    str(ENTRY),
                    "--root",
                    str(root),
                    "--tag",
                    "relay-slow",
                    "--list-files",
                ],
                cwd=root,
                capture_output=True,
                text=True,
                env=environment,
            )
            self.assertEqual(allowed.returncode, 0, allowed.stderr)

    def test_f1_ac4_other_tag_excludes_target_dsh_integration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            code, selected = _list_files(root, "live-llm")
            self.assertEqual(code, 0)
            self.assertNotIn(
                "tests/acceptance/integration/test_integration_sample.py", selected
            )

    def test_skip_unit_leaves_only_the_tagged_integration_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            code, selected = _list_files(root, "target-dsh", skip_unit=True)
            self.assertEqual(code, 0)
            self.assertEqual(
                selected, {"tests/acceptance/integration/test_integration_sample.py"}
            )


class EntryRunTest(unittest.TestCase):
    def test_every_file_is_reported_and_a_failing_file_fails_the_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            _write(root, "tests/acceptance/unit/test_failing_sample.py", FAILING_SAMPLE)
            done = _run(root)
            self.assertEqual(done.returncode, 1)
            # Parallel and serial files all ran, each in its own process.
            self.assertIn("Ran 3 tests", done.stderr)
            self.assertRegex(
                done.stderr, r"(?m)^ok .* tests/acceptance/unit/test_unit_sample\.py$"
            )
            self.assertRegex(
                done.stderr,
                r"(?m)^FAILED .* tests/acceptance/unit/test_failing_sample\.py$",
            )
            # The failing file's own output is shown, and it is named in the summary.
            self.assertIn("left-marker", done.stderr)
            self.assertIn("FAILED (files=1)", done.stderr)

    def test_output_that_is_not_utf8_does_not_stop_the_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            _write(root, "tests/acceptance/unit/test_bytes_sample.py", NON_UTF8_SAMPLE)
            done = _run(root)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("Ran 3 tests", done.stderr)
            self.assertRegex(
                done.stderr, r"(?m)^ok .* tests/acceptance/unit/test_bytes_sample\.py$"
            )

    def test_a_file_that_leaves_a_temp_directory_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            _write(root, "tests/acceptance/unit/test_leaking_sample.py", LEAKING_SAMPLE)
            _write(root, "tests/acceptance/unit/test_tidy_sample.py", TIDY_SAMPLE)
            done = _run(root)
            self.assertEqual(done.returncode, 1, done.stderr)
            # The test itself passed; what it left in its TMPDIR fails the file.
            self.assertRegex(
                done.stderr,
                r"(?m)^FAILED .* tests/acceptance/unit/test_leaking_sample\.py$",
            )
            self.assertRegex(
                done.stderr, r"(?m)^ok .* tests/acceptance/unit/test_tidy_sample\.py$"
            )
            self.assertRegex(done.stderr, r"left in TMPDIR .*: leak-sample-")
            self.assertIn("FAILED (files=1)", done.stderr)

    def test_a_file_that_removes_its_own_tmpdir_passes_and_the_run_goes_on(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            _write(
                root,
                "tests/acceptance/unit/test_self_removing_sample.py",
                SELF_REMOVING_SAMPLE,
            )
            _write(
                root,
                "tests/acceptance/unit/test_later_serial_sample.py",
                LATER_SERIAL_SAMPLE,
            )
            done = _run(root)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertNotIn("Traceback", done.stderr)
            self.assertRegex(
                done.stderr,
                r"(?m)^ok .* tests/acceptance/unit/test_self_removing_sample\.py$",
            )
            self.assertRegex(
                done.stderr,
                r"(?m)^ok .* tests/acceptance/unit/test_later_serial_sample\.py$",
            )
            self.assertIn("Ran 4 tests", done.stderr)

    def test_directories_without_owner_access_are_reported_and_still_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            _write(
                root, "tests/acceptance/unit/test_read_only_sample.py", READ_ONLY_SAMPLE
            )
            done = _run(root)
            self.assertEqual(done.returncode, 1, done.stderr)
            self.assertRegex(
                done.stderr,
                r"(?m)^FAILED .* tests/acceptance/unit/test_read_only_sample\.py$",
            )
            self.assertRegex(done.stderr, r"left in TMPDIR .*: closed, read-only")
            self.assertNotIn("cannot remove", done.stderr)
            # The file's TMPDIR and the run's own temp directory are both gone.
            tmpdir = Path(
                (root / "tests/acceptance/unit/tmpdir.txt").read_text().rstrip("/")
            )
            self.assertFalse(tmpdir.exists(), tmpdir)
            self.assertFalse(tmpdir.parent.exists(), tmpdir.parent)

    def test_skip_unit_runs_only_the_integration_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            done = _run(root, "--tag", "target-dsh", "--skip-unit", target_dsh=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("Ran 1 test in", done.stderr)

    def test_f1_ac4_default_run_passes_unit_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            done = _run(root)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("Ran 2 tests", done.stderr)

    def test_f1_ac4_missing_dependency_skips_and_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            done = _run(root, "--tag", "target-dsh")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("skipped=1", done.stderr)

    def test_f1_ac4_present_dependency_runs_the_integration_test(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            done = _run(root, "--tag", "target-dsh", target_dsh=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("Ran 3 tests", done.stderr)
            self.assertNotIn("skipped", done.stderr)


class EntryRejectionTest(unittest.TestCase):
    def test_f1_ac4_conventions_failure_exits_2_before_tests(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            _write(root, "tests/random/test_misplaced.py", MISPLACED_SAMPLE)
            done = _run(root)
            self.assertEqual(done.returncode, 2)
            self.assertIn("illegal test directory", done.stderr)
            self.assertNotIn("Ran ", done.stderr)

    def test_skip_unit_without_a_tag_is_a_usage_error(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            done = _run(root, "--skip-unit")
            self.assertEqual(done.returncode, 2)
            self.assertNotIn("Ran ", done.stderr)

    def test_f1_ac4_unknown_tag_is_a_usage_error(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_tree(root)
            done = _run(root, "--tag", "pytest")
            self.assertEqual(done.returncode, 2)


if __name__ == "__main__":
    unittest.main()
