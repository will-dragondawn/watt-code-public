"""F2.5 AC-6 unit: cell code cannot start processes directly; sh/sh_bg and libraries can."""

import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402
import spawn_guard  # noqa: E402, I001  (f2_shell put the runtime package on sys.path)

FIRST = "ex1_11111111-1111-4111-8111-111111111111"
MESSAGE = "{} is disabled in the command center; run commands with sh() or sh_bg()."


class F25Ac6SpawnGuardUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spawn_guard.install()
        cls.library_dir = Path(tempfile.mkdtemp(prefix="f25-guard-lib-"))
        cls.addClassCleanup(shutil.rmtree, cls.library_dir, ignore_errors=True)
        (cls.library_dir / "f25_spawning_library.py").write_text(
            "import subprocess\n"
            "def run():\n"
            "    return subprocess.run(['echo', 'library ok'], capture_output=True, text=True).stdout\n"
        )
        sys.path.insert(0, str(cls.library_dir))

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="f25-guard-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.server = f2_shell.server(self.root)

    def run_cell(self, code: str) -> dict:
        return self.server.cell.run(code, FIRST, 2048)

    def test_direct_spawns_from_cell_code_are_refused_with_the_fixed_text(self):
        cases = {
            "import subprocess\nsubprocess.run(['true'])": "subprocess.Popen",
            "import subprocess\nsubprocess.Popen(['true'])": "subprocess.Popen",
            "import subprocess\nsubprocess.check_output(['true'])": "subprocess.Popen",
            "import os\nos.system('true')": "os.system",
            "import os\nos.popen('true')": "os.popen",
            "import os\nos.fork()": "os.fork",
            "import os\nos.spawnlp(os.P_WAIT, 'true', 'true')": "os.spawnlp",
            "import os\nos.posix_spawnp('true', ['true'], {})": "os.posix_spawnp",
            "import os\nos.execvp('true', ['true'])": "os.execvp",
            "import pty\npty.spawn('true')": "pty.spawn",
            "import asyncio\nawait asyncio.create_subprocess_shell('true')": "subprocess.Popen",
            "import multiprocessing\nmultiprocessing.Process(target=print).start()": "multiprocessing.Process.start",
            "import multiprocessing\nwith multiprocessing.Pool(1):\n    pass": "multiprocessing.Process.start",
        }
        for code, name in cases.items():
            outcome = self.run_cell(code)["outcome"]
            self.assertEqual(
                outcome,
                {"kind": "model_error", "traceback": MESSAGE.format(name)},
                code,
            )

    def test_the_refusal_is_a_catchable_permission_error(self):
        result = self.run_cell(
            "import subprocess\n"
            "try:\n    subprocess.run(['true'])\n"
            "except PermissionError as error:\n    show_to_llm(type(error).__mro__[1].__name__, size=40)"
        )
        self.assertEqual(result["outputs"], [{"text": "🔵 [INFO] PermissionError"}])

    def test_libraries_imported_by_the_cell_still_spawn(self):
        result = self.run_cell(
            "import f25_spawning_library\nshow_to_llm(f25_spawning_library.run(), size=40)"
        )
        self.assertEqual(result["outputs"], [{"text": "🔵 [INFO] library ok\n"}])

    def test_sh_and_sh_bg_are_unaffected(self):
        result = self.run_cell(
            "show_to_llm(sh('echo sh ok').stdout, size=20)\njob = sh_bg('echo bg ok', purpose='t')"
        )
        self.assertEqual(result["outputs"], [{"text": "🔵 [INFO] sh ok\n"}])
        job = self.server.cell.namespace["job"]
        deadline = time.monotonic() + 5
        while job.returncode is None and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(job.stdout, "bg ok\n")

    def test_subclassing_and_isinstance_still_work(self):
        import subprocess

        self.assertTrue(
            issubclass(subprocess.Popen, spawn_guard.subprocess.Popen.__mro__[1])
        )
        result = self.run_cell(
            "import subprocess\nclass Mine(subprocess.Popen):\n    pass\nshow_to_llm(issubclass(Mine, subprocess.Popen), size=8)"
        )
        self.assertEqual(result["outputs"], [{"text": "🔵 [INFO] True"}])


if __name__ == "__main__":
    unittest.main()
