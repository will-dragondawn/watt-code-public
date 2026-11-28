"""F5 R18 on the target DSH: the product profile's watt-code preset loads no history rewriter.

The target composes the profile from its shipped web template plus this
repository's preset patch; the effective configuration is read back with
``--dump-config``. Compaction is a per-preset group in the template, so the
watt-code preset must list this project's plugin only, and the template's
top-level compaction entries must be disabled.
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

ROOT = Path(__file__).resolve().parents[3]
PATCH = ROOT / "packages" / "dsh-plugin" / "preset.patch.yml"
REWRITERS = (
    "@deepseek-ai/dsh-compaction-basic",
    "@deepseek-ai/dsh-command-compact",
    "@deepseek-ai/dsh-compaction-tool-result-pruner",
)


def _top_level_entries(text: str) -> list[str]:
    """The dumped profile split into its top-level ``- id:`` entries."""
    return re.split(r"(?m)^(?=- id: )", text)[1:]


@unittest.skipUnless(
    os.environ.get("WATT_CODE_TARGET_DSH"), "WATT_CODE_TARGET_DSH is not set"
)
class F5R18Profile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        target = Path(os.environ["WATT_CODE_TARGET_DSH"]).resolve()
        home = Path(tempfile.mkdtemp(prefix="f5-r18-home-"))
        cls.addClassCleanup(shutil.rmtree, home, True)
        completed = subprocess.run(
            [
                "node",
                "--import",
                "tsx/esm",
                "apps/cli/src/bin.ts",
                "--profile",
                "f5-r18",
                "--patch",
                str(PATCH),
                "--from-default-profile",
                "web",
                "--dump-config",
            ],
            cwd=target,
            env={**os.environ, "DSH_HOME": str(home)},
            capture_output=True,
            text=True,
            timeout=300,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr[-2000:])
        cls.entries = _top_level_entries(completed.stdout)

    def test_the_watt_code_preset_loads_only_this_projects_plugin(self):
        presets = [e for e in self.entries if e.startswith("- id: preset-watt-code\n")]
        self.assertEqual(len(presets), 1)
        preset = presets[0]
        self.assertEqual(
            re.findall(r"(?m)^      - id: (\S+)", preset), ["watt-code-plugin"]
        )
        for name in REWRITERS:
            self.assertNotIn(name, preset)
        self.assertNotIn("compaction", preset)

    def test_it_is_the_default_preset(self):
        registry = [
            e for e in self.entries if e.startswith("- id: agent-preset-registry\n")
        ]
        self.assertEqual(len(registry), 1)
        self.assertIn("default: watt-code", registry[0])

    def test_top_level_compaction_entries_are_disabled(self):
        for name in REWRITERS:
            top = [e for e in self.entries if f"\n  name: '{name}'\n" in e]
            for entry in top:
                self.assertIn("\n  disabled: true\n", entry, name)


if __name__ == "__main__":
    unittest.main()
