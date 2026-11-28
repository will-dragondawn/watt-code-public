"""system-prompt-slots AC-6 unit (invariant 6): no CJK text in the project's source.

Every text this project puts in the model's context is written in its source
files, so the whole tracked source under packages/ is scanned instead of a list
of "model-visible" templates: tool descriptions, SDK docstrings and new notice
modules are covered without being named. Test files and test data are not
source and are skipped.
"""

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
CJK = re.compile("[　-〿㐀-䶿一-鿿＀-￯]")
SOURCE = re.compile(r"\.(ts|py|js)$")


def source_files(root: Path) -> list[Path]:
    """Tracked .ts/.py/.js files under packages/, outside any tests/ directory."""
    listed = subprocess.run(
        ["git", "ls-files", "packages"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return [
        root / name
        for name in listed
        if SOURCE.search(name) and "tests" not in Path(name).parts
    ]


def violations(files: list[Path]) -> list[str]:
    """`path:line` for every line holding a CJK character."""
    found = []
    for path in files:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if CJK.search(line):
                found.append(f"{path}:{number}")
    return found


class SystemPromptSlotsAc6EnglishUnit(unittest.TestCase):
    def test_the_source_has_no_cjk_text(self):
        files = source_files(ROOT)
        self.assertGreater(len(files), 50)
        self.assertEqual(violations(files), [])

    def test_the_four_translated_files_are_scanned(self):
        names = {path.relative_to(ROOT).as_posix() for path in source_files(ROOT)}
        for name in ("finalize.ts", "runtime-notice.ts", "job-notice.ts", "swap.ts"):
            self.assertIn(f"packages/dsh-plugin/src/{name}", names)

    def test_a_template_changed_back_to_chinese_is_caught(self):
        original = (ROOT / "packages/dsh-plugin/src/finalize.ts").read_text(
            encoding="utf-8"
        )
        reverted = original.replace(
            "'Select or create a runtime first.'", "'请先选择或新建 runtime。'"
        )
        self.assertNotEqual(reverted, original)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "finalize.ts"
            path.write_text(reverted, encoding="utf-8")
            self.assertEqual(len(violations([path])), 1)

    def test_test_files_and_data_are_not_scanned(self):
        names = [path.relative_to(ROOT).as_posix() for path in source_files(ROOT)]
        self.assertFalse([name for name in names if "/tests/" in name])
        self.assertFalse([name for name in names if not SOURCE.search(name)])


if __name__ == "__main__":
    unittest.main()
