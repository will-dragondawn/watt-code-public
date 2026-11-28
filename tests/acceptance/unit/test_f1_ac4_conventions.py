"""AC-4 conventions acceptance: the checker rejects misplaced test files,
missing or contradictory parallel/serial markers, and wrong REQUIRES tags, and
pre-commit runs that checker instead of the full suite."""

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"
CHECKER = SCRIPTS / "check_test_conventions.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CONVENTIONS = _load("watt_code_check_test_conventions", CHECKER)


def _write(root: Path, relative: str, body: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def _check(root: Path) -> list[str]:
    return CONVENTIONS.check(root)


class ConventionRejectionTest(unittest.TestCase):
    def test_f1_ac4_empty_tree_is_clean(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(_check(Path(directory)), [])

    def test_f1_ac4_legal_tree_is_clean(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(root, "tests/acceptance/unit/test_parallel.py", "PARALLEL = True\n")
            _write(
                root,
                "tests/acceptance/unit/test_serial.py",
                'SERIAL_REASON = "shared fixture port"\n',
            )
            _write(
                root,
                "tests/acceptance/integration/test_live.py",
                'PARALLEL = True\nREQUIRES = "live-llm"\n',
            )
            _write(
                root,
                "packages/demo/tests/development/unit/test_dev.py",
                "PARALLEL = True\n",
            )
            self.assertEqual(_check(root), [])

    def test_f1_ac4_illegal_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(root, "tests/random/test_misplaced.py", "PARALLEL = True\n")
            problems = _check(root)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn("illegal test directory: tests/random", problems[0])

    def test_f1_ac4_missing_marker_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(root, "tests/acceptance/unit/test_unmarked.py", "import unittest\n")
            problems = _check(root)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn("missing PARALLEL = True or SERIAL_REASON", problems[0])

    def test_f1_ac4_empty_serial_reason_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(root, "tests/acceptance/unit/test_serial.py", 'SERIAL_REASON = ""\n')
            problems = _check(root)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn("SERIAL_REASON must be a non-empty string", problems[0])

    def test_f1_ac4_both_markers_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                "tests/acceptance/unit/test_both.py",
                'PARALLEL = True\nSERIAL_REASON = "shared state"\n',
            )
            problems = _check(root)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn("not both", problems[0])

    def test_f1_ac4_unit_requires_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                "tests/acceptance/unit/test_tagged.py",
                'PARALLEL = True\nREQUIRES = "target-dsh"\n',
            )
            problems = _check(root)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn("unit test must not declare REQUIRES", problems[0])

    def test_f1_ac4_integration_without_requires_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                "tests/acceptance/integration/test_untagged.py",
                "PARALLEL = True\n",
            )
            problems = _check(root)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn("integration test must declare REQUIRES", problems[0])

    def test_f1_ac4_integration_with_unknown_requires_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                "tests/acceptance/integration/test_unknown.py",
                'PARALLEL = True\nREQUIRES = "pytest"\n',
            )
            problems = _check(root)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn(
                'REQUIRES must be "target-dsh", "relay-slow", "live-llm" or "panda"',
                problems[0],
            )

    def test_f1_ac4_serial_with_reason_is_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                "tests/acceptance/unit/test_serial.py",
                'SERIAL_REASON = "spawns a server"\n',
            )
            self.assertEqual(_check(root), [])


# Built from pieces so this file itself does not trip the check it tests.
TMP = "/" + "tmp"


class HardcodedTmpTest(unittest.TestCase):
    def test_a_temp_directory_under_a_hardcoded_tmp_is_rejected(self):
        samples = {
            "tests/acceptance/unit/test_dir.py": f'PARALLEL = True\nimport tempfile\ntempfile.mkdtemp(dir="{TMP}")\n',
            "tests/acceptance/unit/test_mkdir.py": f'PARALLEL = True\nfrom pathlib import Path\nPath("{TMP}/sample").mkdir()\n',
            "tests/support/makedirs.py": f'import os\nos.makedirs("{TMP}/sample", exist_ok=True)\n',
            "tests/support/write.py": f'open("{TMP}/sample.txt", "w").close()\n',
            "tests/acceptance/unit/helpers/write.mjs": f"writeFileSync(join('{TMP}/sample', 'f'), 'x')\n",
            "tests/acceptance/unit/helpers/sample.mjs": f"mkdtempSync('{TMP}/sample-')\n",
            "packages/demo/tests/helper.mts": f"const d = mkdtempSync(`{TMP}/d-`)\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative, body in samples.items():
                _write(root, relative, body)
            problems = _check(root)
            self.assertEqual(len(problems), len(samples), problems)
            for relative in samples:
                self.assertTrue(
                    any(problem.startswith(f"{relative}:") for problem in problems),
                    (relative, problems),
                )
            self.assertIn("hardcoded /tmp", problems[0])

    def test_a_tmp_path_as_data_is_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                "tests/acceptance/unit/test_data.py",
                "PARALLEL = True\nimport tempfile\nimport unittest\n"
                f'CWD = "{TMP}/x"\ntempfile.mkdtemp(prefix="ok-")\n'
                "class Data(unittest.TestCase):\n"
                "    def test_tmp_is_a_string(self):\n"
                f'        self.assertEqual("{TMP}", "/" + "tmp")\n'
                f'        self.assertFalse(open("{TMP}/x").closed is None)\n',
            )
            _write(
                root,
                "tests/acceptance/unit/helpers/data.mjs",
                f"const record = {{ cwd: '{TMP}/x' }}\nassert.equal(path, '{TMP}')\n",
            )
            self.assertEqual(_check(root), [])


class ConventionCliTest(unittest.TestCase):
    def _run(self, root: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CHECKER), "--root", str(root)],
            cwd=root,
            capture_output=True,
            text=True,
        )

    def test_f1_ac4_cli_exits_0_on_clean_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(root, "tests/acceptance/unit/test_parallel.py", "PARALLEL = True\n")
            done = self._run(root)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("test conventions: 1 test files ok", done.stdout)

    def test_f1_ac4_cli_exits_1_and_prints_the_problem(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(root, "tests/acceptance/unit/test_unmarked.py", "import unittest\n")
            done = self._run(root)
            self.assertEqual(done.returncode, 1)
            self.assertIn("problem:", done.stderr)
            self.assertIn("missing PARALLEL = True or SERIAL_REASON", done.stderr)


class PreCommitConfigTest(unittest.TestCase):
    def test_f1_ac4_pre_commit_runs_the_conventions_check_only(self):
        config = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
        self.assertIn("id: test-conventions", config)
        self.assertIn("python3 scripts/check_test_conventions.py", config)
        self.assertIn("pass_filenames: false", config)
        self.assertNotIn("scripts/test.py", config)


if __name__ == "__main__":
    unittest.main()
