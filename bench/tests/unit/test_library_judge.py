"""bench-library-tasks AC-3 unit: the judge's in-container swap of src_dir, its counting and its setup script."""

import io
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
import venv
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from watt_bench.panda import leak_scan  # noqa: E402
from watt_bench.panda import library_judge as judge  # noqa: E402


def packed(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, text in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(text.encode())
            archive.addfile(info, io.BytesIO(text.encode()))
    return buffer.getvalue()


class Swap(unittest.TestCase):
    """The script the judge runs inside the container, here against a throwaway venv."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.root = self.tmp / "testbed"
        (self.root / "src" / "lib" / "tests").mkdir(parents=True)
        (self.root / "src" / "lib" / "__init__.py").write_text("WHO = 'reference'\n")
        (self.root / "src" / "lib" / "tests" / "test_lib.py").write_text(
            "# reference tests\n"
        )
        venv.create(self.tmp / "venv", with_pip=False)
        self.python = self.tmp / "venv" / "bin" / "python"
        self.site = next((self.tmp / "venv" / "lib").glob("python*/site-packages"))
        (self.tmp / "swap.py").write_text(judge.SWAP)
        (self.tmp / "src.tar.gz").write_bytes(
            packed(
                {
                    "src/lib/__init__.py": "WHO = 'contestant'\n",
                    "src/lib/tests/test_lib.py": "# the contestant's own file\n",
                }
            )
        )

    def swap(self, tests: str = "src/lib/tests") -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                str(self.python),
                "-I",
                str(self.tmp / "swap.py"),
                str(self.root),
                str(self.tmp / "src.tar.gz"),
                "src/lib/",
                tests,
                "lib",
            ],
            capture_output=True,
            text=True,
        )

    def test_an_editable_install_tests_the_swapped_in_copy_and_keeps_reference_tests(
        self,
    ):
        (self.site / "lib.pth").write_text(f"{self.root / 'src'}\n")
        done = self.swap()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            (self.root / "src" / "lib" / "__init__.py").read_text(),
            "WHO = 'contestant'\n",
        )
        self.assertEqual(
            (self.root / "src" / "lib" / "tests" / "test_lib.py").read_text(),
            "# reference tests\n",
        )
        who = subprocess.run(
            [str(self.python), "-I", "-c", "import lib; print(lib.WHO)"],
            capture_output=True,
            text=True,
        ).stdout.strip()
        self.assertEqual(who, "contestant")

    def test_a_copy_installed_into_site_packages_is_refused_not_scored(self):
        (self.site / "lib").mkdir()
        (self.site / "lib" / "__init__.py").write_text("WHO = 'installed copy'\n")
        done = self.swap()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("not to the swapped-in src/lib", done.stderr)
        self.assertIn("site-packages", done.stderr)

    def test_a_src_dir_that_does_not_come_back_is_refused(self):
        (self.site / "lib.pth").write_text(f"{self.root / 'src'}\n")
        (self.tmp / "src.tar.gz").write_bytes(packed({}))
        done = self.swap(tests="tests")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("resolves to None", done.stderr)

    def test_an_archive_cannot_write_outside_the_repository(self):
        (self.site / "lib.pth").write_text(f"{self.root / 'src'}\n")
        (self.tmp / "src.tar.gz").write_bytes(
            packed({"src/lib/__init__.py": "", "../escaped.txt": "x"})
        )
        self.assertNotEqual(self.swap().returncode, 0)
        self.assertFalse((self.tmp / "escaped.txt").exists())


class Counting(unittest.TestCase):
    def test_outcomes_from_a_report_log_cut_off_mid_line(self):
        entries = [
            {"$report_type": "SessionStart"},
            {
                "$report_type": "TestReport",
                "nodeid": "t::a",
                "when": "setup",
                "outcome": "passed",
            },
            {
                "$report_type": "TestReport",
                "nodeid": "t::a",
                "when": "call",
                "outcome": "passed",
            },
            {
                "$report_type": "TestReport",
                "nodeid": "t::b",
                "when": "call",
                "outcome": "failed",
            },
            {
                "$report_type": "TestReport",
                "nodeid": "t::c",
                "when": "setup",
                "outcome": "failed",
            },
            {
                "$report_type": "TestReport",
                "nodeid": "t::d",
                "when": "call",
                "outcome": "passed",
            },
            {
                "$report_type": "TestReport",
                "nodeid": "t::d",
                "when": "teardown",
                "outcome": "failed",
            },
            {
                "$report_type": "TestReport",
                "nodeid": "t::e",
                "when": "setup",
                "outcome": "skipped",
            },
        ]
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "log.jsonl"
            log.write_text(
                "".join(json.dumps(e) + "\n" for e in entries)
                + '{"$report_type": "TestRep'
            )
            self.assertEqual(
                judge.outcomes(log),
                {"t::a": "passed", "t::b": "failed", "t::c": "error", "t::d": "error"},
            )
            self.assertEqual(judge.outcomes(Path(temp) / "missing.jsonl"), {})

    def test_the_setup_follows_commit0_at_the_reference_commit(self):
        script = judge.setup_script(
            {
                "repo": "commit-0/lib",
                "reference_commit": "r" * 40,
                "setup": {
                    "python": "3.10",
                    "pre_install": ["apt-get update", "apt-get install clang"],
                    "packages": ["requirements.txt"],
                    "pip_packages": ["pytest>=7,<8"],
                    "install": "pip install -e .[dev]",
                },
            }
        )
        lines = script.splitlines()
        self.assertIn(f"git reset --hard {'r' * 40}", lines)
        self.assertIn("apt-get install -y --no-install-recommends clang", lines)
        self.assertIn("uv pip install -r requirements.txt", lines)
        self.assertIn("uv pip install 'pytest>=7,<8'", lines)
        self.assertLess(lines.index("uv pip install -e .[dev]"), len(lines) - 1)
        self.assertEqual(
            lines[-1], "uv pip install -U pytest pytest-timeout pytest-reportlog"
        )
        self.assertEqual(
            judge.image_tag("commit-0/Jinja"), "watt-bench.library.jinja:latest"
        )


class LeakScan(unittest.TestCase):
    def test_reference_commit_everywhere_and_test_names_in_the_bench_records(self):
        with tempfile.TemporaryDirectory() as temp:
            root, state = Path(temp) / "packed", Path(temp) / "state"
            (state / "commit-0__lib").mkdir(parents=True)
            (state / "commit-0__lib" / "reference-sha256-1.json").write_text(
                json.dumps(
                    [
                        "tests/test_a.py::TestX::test_round_trip[1]",
                        "tests/test_a.py::test_empty_input",
                    ]
                )
            )
            names = leak_scan.test_names(state, "commit-0/lib")
            self.assertEqual(names, {"test_round_trip", "test_empty_input"})
            run = root / "runs" / "r1" / "results" / "commit-0__lib" / "c" / "1"
            run.mkdir(parents=True)
            (root / "problem-sets").mkdir()
            (root / "problem-sets" / "a-1.json").write_text('{"instances": []}')
            (run / "judge.json").write_text('{"passed": 3}')
            (run / "session.jsonl").write_text("def test_round_trip(): ...\n")
            (run / "src.tar.gz").write_bytes(b"\0\0" + b"r" * 40)
            (run / "src").mkdir()
            (run / "src" / "tests.py").write_text("def test_empty_input(value): ...\n")
            reference = "r" * 40
            self.assertEqual(leak_scan.scan(root, [reference], sorted(names)), [])
            (run / "judge.json").write_text('{"passed": 3, "last": "test_empty_input"}')
            (run / "session.jsonl").write_text(f"git show {reference}\n")
            self.assertEqual(
                leak_scan.scan(root, [reference], sorted(names)),
                [
                    "runs/r1/results/commit-0__lib/c/1/judge.json: test_empty_input",
                    f"runs/r1/results/commit-0__lib/c/1/session.jsonl: {reference}",
                ],
            )


if __name__ == "__main__":
    unittest.main()
