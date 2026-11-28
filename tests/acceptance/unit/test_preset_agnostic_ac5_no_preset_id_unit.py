"""preset-agnostic AC-5 unit (invariant 7): product code never branches on a preset id.

Every session in the Watt Code profile is a Watt Code session, whatever preset
it uses, so nothing under packages/ may read or compare a session's preset id.
The scan covers tracked .ts files outside any tests/ directory and reports the
three patterns the old gate used: the PRESET_ID constant, the Session
projection's projectionValues, and agentPreset (the projection key; the DSH
service name agentPresets is a different word and is not matched).
"""

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
PATTERNS = {
    "PRESET_ID": re.compile(r"\bPRESET_ID\b"),
    "projectionValues": re.compile(r"\bprojectionValues\b"),
    "agentPreset": re.compile(r"\bagentPreset\b"),
}


def source_files(root: Path) -> list[Path]:
    """Tracked .ts files under packages/, outside any tests/ directory."""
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
        if name.endswith(".ts") and "tests" not in Path(name).parts
    ]


def violations(files: list[Path]) -> list[str]:
    """`path:line pattern` for every line holding one of the patterns."""
    found = []
    for path in files:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for name, pattern in PATTERNS.items():
                if pattern.search(line):
                    found.append(f"{path}:{number} {name}")
    return found


class PresetAgnosticAc5NoPresetIdUnit(unittest.TestCase):
    def test_product_code_has_no_preset_id_branch(self):
        files = source_files(ROOT)
        self.assertGreater(len(files), 30)
        self.assertEqual(violations(files), [])

    def test_the_two_former_gates_are_scanned(self):
        names = {path.relative_to(ROOT).as_posix() for path in source_files(ROOT)}
        self.assertIn("packages/dsh-plugin/src/client/index.ts", names)
        self.assertIn("packages/dsh-plugin/src/client/slots-view.ts", names)
        self.assertIn("packages/dsh-plugin/src/index.ts", names)

    def test_each_pattern_added_back_is_caught(self):
        lines = {
            "PRESET_ID": "export const PRESET_ID = 'watt-code'",
            "projectionValues": "  readonly projectionValues?: { readonly x?: unknown }",
            "agentPreset": "  if (state.byId[id]?.agentPreset !== 'watt-code') return null",
        }
        with tempfile.TemporaryDirectory() as directory:
            for name, line in lines.items():
                path = Path(directory) / f"{name}.ts"
                path.write_text(f"const before = 1\n{line}\n", encoding="utf-8")
                self.assertEqual(violations([path]), [f"{path}:2 {name}"])

    def test_the_dsh_service_name_is_not_a_preset_id_read(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "service.ts"
            path.write_text(
                "const presets = ctx.get('agentPresets')\n", encoding="utf-8"
            )
            self.assertEqual(violations([path]), [])


if __name__ == "__main__":
    unittest.main()
