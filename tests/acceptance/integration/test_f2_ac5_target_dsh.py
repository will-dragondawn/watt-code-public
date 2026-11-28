"""F2 AC-5 target-DSH: the dedicated -I runtime Python is separate from the project Python.

A one-off external Python stands in for "the system Python on PATH": a wheel is
pip-installed into it with --break-system-packages, and a PYTHONPATH sentinel
package is exported. sh's python3 sees the installed package; the runtime sees
neither, and PATH/VIRTUAL_ENV reach it unchanged. The host Python is untouched.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))

import f15_env  # noqa: E402

VERSION = (f15_env.ROOT / "scripts" / "runtime-python-version").read_text().strip()
PYTHON_ROOT = Path.home() / ".cache" / "watt-code" / "python"


def dedicated_python() -> str | None:
    if shutil.which("uv") is None:
        return None
    found = subprocess.run(
        [
            "uv",
            "python",
            "find",
            "--managed-python",
            "--no-project",
            "--system",
            VERSION,
        ],
        env={
            **os.environ,
            "UV_PYTHON_INSTALL_DIR": str(PYTHON_ROOT),
            "UV_CACHE_DIR": str(Path.home() / ".cache" / "watt-code" / "uv-cache"),
        },
        capture_output=True,
        text=True,
    )
    return found.stdout.strip() if found.returncode == 0 else None


def build_wheel(directory: Path) -> Path:
    wheel = directory / "f2_ext_pkg-0.1-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("f2_ext_pkg/__init__.py", "MARK = 'ext'\n")
        info = "f2_ext_pkg-0.1.dist-info"
        archive.writestr(
            f"{info}/METADATA",
            "Metadata-Version: 2.1\nName: f2-ext-pkg\nVersion: 0.1\n",
        )
        archive.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: f2\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        archive.writestr(f"{info}/RECORD", "")
    return wheel


PYTHON = dedicated_python()


@unittest.skipUnless(f15_env.skip_reason() is None, f15_env.skip_reason() or "")
@unittest.skipUnless(
    PYTHON, "the dedicated runtime Python is not installed; run scripts/deploy.sh once"
)
class F2Ac5PythonTargetDsh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = Path(tempfile.mkdtemp(prefix="f2-ac5-"))
        cls.addClassCleanup(shutil.rmtree, work, True)
        external = work / "external"
        subprocess.run(
            [
                os.environ.get(
                    "WATT_CODE_TEST_PYTHON",
                    "/opt/homebrew/opt/python@3.14/bin/python3.14",
                ),
                "-m",
                "venv",
                str(external),
            ],
            check=True,
        )
        subprocess.run(
            [
                str(external / "bin" / "pip"),
                "install",
                "-q",
                "--no-index",
                "--break-system-packages",
                str(build_wheel(work)),
            ],
            check=True,
        )
        pythonpath = work / "pythonpath"
        (pythonpath / "f2_pythonpath_pkg").mkdir(parents=True)
        (pythonpath / "f2_pythonpath_pkg" / "__init__.py").write_text("")
        cls.external_bin = str(external / "bin")
        cls.venv = str(external)
        result = f15_env.run_scenario(
            "f2-ac5-python",
            {
                "F15_PYTHON": PYTHON,
                "PATH": f"{cls.external_bin}:{os.environ['PATH']}",
                "VIRTUAL_ENV": cls.venv,
                "PYTHONPATH": str(pythonpath),
            },
        )
        text = result["cell"]["outputs"][0]["text"]
        cls.report = json.loads(text[text.index("{") :])

    def test_the_runtime_is_the_dedicated_isolated_python(self):
        self.assertEqual(
            os.path.realpath(self.report["executable"]), os.path.realpath(PYTHON)
        )
        self.assertEqual(self.report["version"], VERSION)
        self.assertEqual(self.report["isolated"], 1)

    def test_project_installs_reach_sh_but_not_the_runtime(self):
        self.assertEqual(self.report["shExt"], "True")
        self.assertFalse(self.report["runtimeExt"])
        self.assertFalse(self.report["runtimePythonPath"])

    def test_path_and_virtual_env_are_not_rewritten(self):
        # The plugin's tool directory comes first (invariant 2); the launch PATH follows untouched.
        self.assertTrue(self.report["path"][0].endswith("/watt-code-runtimes/bin"))
        self.assertEqual(self.report["path"][1], self.external_bin)
        self.assertEqual(self.report["venv"], self.venv)


if __name__ == "__main__":
    unittest.main()
