"""F6 AC-4 unit: SWAPPED_OUT is an absolute Path to swapped-out.txt in the runtime's directory."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402

DIST = f2_shell.ROOT / "packages" / "dsh-plugin" / "dist"

CELL = """
import pathlib
show_to_llm("|".join([
    str(isinstance(SWAPPED_OUT, pathlib.Path)),
    str(SWAPPED_OUT.is_absolute()),
    str(SWAPPED_OUT.parent),
    SWAPPED_OUT.name,
    str(SWAPPED_OUT.exists()),
    str(pathlib.Path.cwd() in SWAPPED_OUT.parents),
]), size=2000)
"""


class F6Ac4NameUnit(unittest.TestCase):
    def test_the_name_in_a_fresh_runtime(self):
        root = Path(tempfile.mkdtemp(prefix="f6-ac4-")).resolve()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        journal = f2_shell.MemoryJournal()
        instance = f2_shell.server(str(root), journal)
        log_dir = os.path.dirname(journal.current_path)
        previous = os.getcwd()
        os.chdir(root)
        try:
            result = f2_shell.run(instance, CELL)
        finally:
            os.chdir(previous)
        self.assertEqual(result["outcome"], {"kind": "ok"}, result)
        self.assertEqual(
            result["outputs"],
            [{"text": f"🔵 [INFO] True|True|{log_dir}|swapped-out.txt|False|False"}],
        )

    def test_no_other_public_name_was_added(self):
        # Before the first cell: show_to_llm is bound when a cell runs.
        root = tempfile.mkdtemp(prefix="f6-ac4-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        instance = f2_shell.server(root)
        public = {name for name in instance.cell.namespace if not name.startswith("_")}
        self.assertEqual(
            public,
            {
                "SWAPPED_OUT",
                "edit_file",
                "jobs",
                "image_to_llm",
                "read_file",
                "sh",
                "sh_bg",
                "svc",
                "svc_bg",  # added by service-background-calls
                "write_file",
            },
        )

    @unittest.skipUnless(
        (DIST / "swapped-out.js").is_file(),
        "plugin artifacts are missing; run scripts/build.py",
    )
    def test_host_and_runtime_use_the_same_file_name(self):
        completed = subprocess.run(
            [
                "node",
                "-e",
                "import(process.argv[1]).then(m => console.log(m.SWAPPED_OUT_FILE))",
                (DIST / "swapped-out.js").as_uri(),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        self.assertEqual(
            completed.stdout.strip(), f2_shell.runtime_server.SWAPPED_OUT_FILE
        )
