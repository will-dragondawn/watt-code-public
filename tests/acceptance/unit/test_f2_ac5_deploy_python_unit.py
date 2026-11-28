"""AC-5 unit: deploy.sh installs and validates the runtime's dedicated Python.

deploy.sh runs against a fake target checkout, a temporary HOME and a fake
``uv`` on PATH, so nothing is downloaded and no DSH starts: every scenario
stops at the Python step or at the build that follows it.
"""

import hashlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DEPLOY = ROOT / "scripts" / "deploy.sh"
VERSION = (ROOT / "scripts" / "runtime-python-version").read_text().strip()
LOCK_HASH = hashlib.sha256(
    (ROOT / "packages" / "runtime" / "requirements.lock").read_bytes()
).hexdigest()

FAKE_UV = """#!/bin/bash
echo "$*" >> "$FAKE_UV_LOG"
case "$1 $2" in
  "python install") exit 0 ;;
  "python find") [ -n "$FAKE_UV_FIND" ] && echo "$FAKE_UV_FIND" && exit 0; exit 2 ;;
  "pip install") exit 0 ;;
esac
if [ "$1" = venv ]; then  # the environment's python is a copy of the base one
  mkdir -p "${@: -1}/bin" && cp "$5" "${@: -1}/bin/python" && exit 0
fi
exit 3
"""


def fake_python(path: Path, version: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/bash\necho {version}\n")
    path.chmod(0o755)


class F2Ac5DeployPythonUnit(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="f2-ac5-"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home = self.tmp / "home"
        self.python_root = self.home / ".cache" / "watt-code" / "python"
        self.python_root.mkdir(parents=True)  # what a real `uv python install` leaves
        # deploy.sh builds the runtime environment on that Python and uses its python.
        self.environment = (
            self.home / ".cache" / "watt-code" / "runtime-env" / LOCK_HASH
        )
        target = self.tmp / "target"
        (target / "apps" / "cli" / "src").mkdir(parents=True)
        (target / "apps" / "cli" / "src" / "bin.ts").write_text("")
        (target / ".dsh-home" / "profiles" / "watt-code").mkdir(parents=True)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "uv").write_text(FAKE_UV)
        (bin_dir / "uv").chmod(0o755)
        self.log = self.tmp / "uv.log"
        self.env = {
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "HOME": str(self.home),
            "WATT_CODE_TARGET_DSH": str(target),
            "WATT_CODE_ANY_DSH": "1",  # the fake target is not a git checkout
            "WATT_CODE_DSH_HOME": str(self.tmp / "dsh-home"),
            "FAKE_UV_LOG": str(self.log),
        }

    def deploy(
        self, find: str = "", path: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        env = {**self.env, "FAKE_UV_FIND": find}
        if path is not None:
            env["PATH"] = path
        return subprocess.run(
            ["/bin/bash", str(DEPLOY)],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def uv_calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_installs_from_the_single_version_source_every_run(self):
        python = self.python_root / f"cpython-{VERSION}" / "bin" / "python3.14"
        fake_python(python, VERSION)
        for _ in range(2):
            completed = self.deploy(find=str(python))
            self.assertIn(
                f"runtime Python {VERSION} at {self.environment}/bin/python",
                completed.stdout,
                completed.stderr,
            )
        # Built once from the lock file on the dedicated Python, then reused.
        self.assertEqual(
            [call for call in self.uv_calls() if call.split()[0] in ("venv", "pip")],
            [
                f"venv --quiet --clear --python {python} {self.environment}",
                f"pip install --quiet --python {self.environment}/bin/python"
                f" --require-hashes -r {ROOT}/packages/runtime/requirements.lock",
            ],
        )
        install = f"python install --install-dir {self.python_root} --no-bin {VERSION}"
        self.assertEqual(
            [call for call in self.uv_calls() if call.startswith("python install")],
            [install, install],
        )
        self.assertIn(
            f"python find --managed-python --no-project --system {VERSION}",
            self.uv_calls(),
        )

    def test_refuses_a_python_outside_the_dedicated_root(self):
        python = self.tmp / "elsewhere" / "bin" / "python3.14"
        fake_python(python, VERSION)
        completed = self.deploy(find=str(python))
        self.assertEqual(completed.returncode, 2)
        self.assertIn("outside", completed.stderr)
        self.assertNotIn("building", completed.stdout)

    def test_refuses_a_symlink_that_leaves_the_dedicated_root(self):
        real = self.tmp / "elsewhere" / "bin" / "python3.14"
        fake_python(real, VERSION)
        link = self.python_root / "link" / "python3.14"
        link.parent.mkdir()
        link.symlink_to(real)
        completed = self.deploy(find=str(link))
        self.assertEqual(completed.returncode, 2)
        self.assertIn("outside", completed.stderr)

    def test_refuses_a_patch_version_mismatch(self):
        python = self.python_root / "cpython-other" / "bin" / "python3.14"
        fake_python(python, "3.14.99")
        completed = self.deploy(find=str(python))
        self.assertEqual(completed.returncode, 2)
        self.assertIn(f"expected {VERSION}", completed.stderr)
        self.assertNotIn("building", completed.stdout)

    def test_refuses_when_uv_cannot_find_it(self):
        completed = self.deploy(find="")
        self.assertEqual(completed.returncode, 2)
        self.assertIn("cannot find", completed.stderr)

    def test_refuses_without_uv_and_never_falls_back_to_path(self):
        bare = self.tmp / "bare"
        bare.mkdir()
        fake_python(bare / "python3.14", VERSION)
        completed = self.deploy(path=f"{bare}:/usr/bin:/bin")
        self.assertEqual(completed.returncode, 2)
        self.assertIn("uv is required", completed.stderr)

    def test_old_python_override_is_ignored(self):
        python = self.python_root / f"cpython-{VERSION}" / "bin" / "python3.14"
        fake_python(python, VERSION)
        other = self.tmp / "override" / "python3.14"
        fake_python(other, VERSION)
        env_backup = dict(self.env)
        self.env["WATT_CODE_PYTHON"] = str(other)
        try:
            completed = self.deploy(find=str(python))
        finally:
            self.env = env_backup
        self.assertIn(f"at {self.environment}/bin/python", completed.stdout)
        self.assertIn(
            f"venv --quiet --clear --python {python} {self.environment}",
            self.uv_calls(),
        )
        self.assertNotIn(str(other), "\n".join(self.uv_calls()) + completed.stdout)


if __name__ == "__main__":
    unittest.main()
