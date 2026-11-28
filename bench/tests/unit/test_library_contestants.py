"""bench-library-tasks AC-4 unit: the two single-agent contestants are copies of the target DSH's own presets."""

import difflib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from watt_bench import contestants  # noqa: E402

DIRECTORY = Path(__file__).resolve().parents[2] / "contestants"
TARGET = os.environ.get("WATT_CODE_TARGET_DSH", "")
# A preset file in the shape the target DSH ships them.
PRESET = """\
# Agent preset ptc.
- insert:
    - id: preset-ptc
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        id: ptc
        order: 2
        plugins:
          - id: tool-bash
            name: '@deepseek-ai/dsh-tool-bash'
            disabled: !!js process.platform === 'win32'
          - id: compaction
            name: cordis:group
            config:
              - id: compaction-basic
                name: '@deepseek-ai/dsh-compaction-basic'
          - id: delegation
            name: cordis:group
            config:
              - id: tool-subagent
                name: '@deepseek-ai/dsh-tool-subagent'
              - id: tool-workflow
                name: '@deepseek-ai/dsh-tool-workflow'
          - id: tool-ask-user
            name: '@deepseek-ai/dsh-tool-ask-user'
          - id: tool-web
            name: '@deepseek-ai/dsh-tool-web'
            config:
              fetch: true
          - id: tool-executor-ptc
            name: '@deepseek-ai/dsh-tool-executor-ptc'
          - id: present
            name: '@deepseek-ai/dsh-tool-present'
"""
DELEGATION = PRESET[
    PRESET.index("          - id: delegation") : PRESET.index(
        "          - id: tool-executor-ptc"
    )
]
EXECUTOR = PRESET[
    PRESET.index("          - id: tool-executor-ptc") : PRESET.index(
        "          - id: present"
    )
]


def changed(before: str, after: str) -> tuple[list[str], list[str]]:
    """(lines only in before, lines only in after), in order."""
    diff = list(difflib.ndiff(before.splitlines(), after.splitlines()))
    return (
        [line[2:] for line in diff if line.startswith("- ")],
        [line[2:] for line in diff if line.startswith("+ ")],
    )


class SingleAgentCopy(unittest.TestCase):
    def test_only_the_listed_entries_go_and_only_the_ids_change(self):
        copy = contestants.single_agent_copy(PRESET, "ptc", persistent_ptc=False)
        self.assertTrue(copy.startswith(contestants.WEB_OFF))
        removed, added = changed(PRESET, copy.removeprefix(contestants.WEB_OFF))
        self.assertEqual(
            removed,
            ["    - id: preset-ptc", "        id: ptc", *DELEGATION.splitlines()],
        )
        self.assertEqual(
            added, ["    - id: preset-ptc-single", "        id: ptc-single"]
        )
        self.assertIn("disabled: !!js process.platform === 'win32'", copy)
        self.assertIn("compaction-basic", copy)

    def test_the_persistent_copy_differs_in_the_executor_only(self):
        plain = contestants.single_agent_copy(PRESET, "ptc", persistent_ptc=False)
        persistent = contestants.single_agent_copy(PRESET, "ptc", persistent_ptc=True)
        removed, added = changed(plain, persistent)
        # The executor's two lines move into the group that also holds its retained runtime.
        self.assertEqual(removed, EXECUTOR.splitlines())
        self.assertEqual(added, contestants.PERSISTENT_PTC.splitlines())
        self.assertIn("executionMode: persistent-in-memory", persistent)
        self.assertIn("ptcRuntime: true", persistent)

    def test_a_preset_without_its_id_lines_is_refused(self):
        with self.assertRaisesRegex(contestants.ContestantError, "no single line"):
            contestants.single_agent_copy(PRESET, "standard", persistent_ptc=False)


class Loading(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.target = self.root / "dsh"
        presets = self.target / contestants.PRESET_FILES
        presets.mkdir(parents=True)
        (presets / "ptc.patch.yml").write_text(PRESET)
        (presets / "standard.patch.yml").write_text(
            PRESET.replace("preset-ptc", "preset-standard").replace(
                "        id: ptc\n", "        id: standard\n"
            )
        )
        self.directory = self.root / "contestants"
        self.directory.mkdir()

    def write(self, name: str, patch: str) -> None:
        (self.directory / f"{name}.patch.yml").write_text(patch)
        (self.directory / f"{name}.json").write_text(
            json.dumps(
                {
                    "v": 1,
                    "name": name,
                    "profile_patch": f"{name}.patch.yml",
                    "setup": "none",
                    "goal_after_prompt": True,
                }
            )
        )

    def test_a_copy_loads_with_its_preset_id(self):
        self.write("p", contestants.single_agent_copy(PRESET, "ptc", True))
        loaded = contestants.load(self.directory, "p", self.target)
        self.assertEqual(loaded.preset, "ptc-single")
        self.assertEqual(
            loaded.render_patch(self.root, "py", "old"), loaded.patch_template
        )

    def test_the_copy_without_a_retained_runtime_loads_too(self):
        self.write("p", contestants.single_agent_copy(PRESET, "ptc", False))
        loaded = contestants.load(self.directory, "p", self.target)
        self.assertEqual(loaded.preset, "ptc-single")
        self.assertNotIn("persistent-in-memory", loaded.patch_template)

    def test_one_changed_byte_or_another_setting_is_refused(self):
        good = contestants.single_agent_copy(PRESET, "ptc", True)
        for label, patch in (
            (
                "one byte",
                good.replace("fetch", "fetcH") if "fetch" in good else good + " ",
            ),
            (
                "compaction removed",
                good.replace("              - id: compaction-basic\n", ""),
            ),
            ("a model row added", good + "- id: llm-x\n  config: {model: other}\n"),
        ):
            with self.subTest(label):
                self.write("p", patch)
                with self.assertRaisesRegex(
                    contestants.ContestantError, "neither JSON nor"
                ):
                    contestants.load(self.directory, "p", self.target)

    def test_provider_entries_are_appended_to_either_form(self):
        entries = [{"insert": [{"id": "codex", "name": "/x/codex"}]}]
        self.assertEqual(
            json.loads(
                contestants.with_entries('[{"id": "a", "disabled": true}]', entries)
            ),
            [{"id": "a", "disabled": True}, *entries],
        )
        copy = contestants.single_agent_copy(PRESET, "ptc", True)
        self.assertEqual(
            contestants.with_entries(copy, entries),
            copy + '- {"insert": [{"id": "codex", "name": "/x/codex"}]}\n',
        )


@unittest.skipUnless(TARGET, "WATT_CODE_TARGET_DSH is not set")
class ShippedPresets(unittest.TestCase):
    def test_the_single_agent_contestants_are_copies_of_the_target_dsh_presets(self):
        for name, source, persistent, preset in (
            ("dsh-native-single", "standard", False, "standard-single"),
            ("dsh-ptc-persistent", "ptc", True, "ptc-single"),
            ("dsh-ptc-single", "ptc", False, "ptc-single"),
        ):
            with self.subTest(name):
                shipped = (
                    Path(TARGET) / contestants.PRESET_FILES / f"{source}.patch.yml"
                ).read_text("utf-8")
                stored = (DIRECTORY / f"{name}.patch.yml").read_text("utf-8")
                self.assertEqual(
                    stored, contestants.single_agent_copy(shipped, source, persistent)
                )
                loaded = contestants.load(DIRECTORY, name, Path(TARGET))
                self.assertEqual(
                    (loaded.preset, loaded.setup, loaded.goal_after_prompt),
                    (preset, "none", True),
                )
                removed, _ = changed(shipped, stored)
                ids = [
                    line.split("id: ")[1]
                    for line in removed
                    if line.startswith("          - id: ")
                ]
                self.assertEqual(
                    ids,
                    ["delegation", "tool-ask-user", "tool-web"]
                    + (["tool-executor-ptc"] if persistent else []),
                )
                for kept in ("compaction-basic", "tool-goal", "tool-bash", "tool-todo"):
                    self.assertIn(f"- id: {kept}\n", stored)
                for gone in (
                    "tool-subagent",
                    "tool-workflow",
                    "dsh-tool-web",
                    "ask-user",
                ):
                    self.assertNotIn(gone, stored.removeprefix(contestants.WEB_OFF))


if __name__ == "__main__":
    unittest.main()


class SwapSettings(unittest.TestCase):
    """A watt-code contestant may carry swap settings; the worker sets them before the first session."""

    def write(self, directory: Path, **extra) -> None:
        record = {
            "v": 1,
            "name": "c",
            "profile_patch": "watt-code.patch.yml",
            "setup": "watt-runtime",
            "goal_after_prompt": False,
            **extra,
        }
        (directory / "c.json").write_text(json.dumps(record))
        (directory / "watt-code.patch.yml").write_text(
            (DIRECTORY / "watt-code.patch.yml").read_text("utf-8")
        )

    def test_the_shipped_low_watermark_contestant_loads_its_settings(self):
        loaded = contestants.load(DIRECTORY, "watt-code-swap-30-15")
        plain = contestants.load(DIRECTORY, "watt-code")
        self.assertEqual(
            loaded.swap_settings,
            {"v": 2, "highPercent": 30, "lowPercent": 15, "keepCycles": 5},
        )
        self.assertEqual(
            (loaded.patch_sha256, loaded.setup), (plain.patch_sha256, plain.setup)
        )
        self.assertIsNone(plain.swap_settings)

    def test_settings_that_are_not_an_object_or_not_for_watt_code_are_refused(self):
        for extra in (
            {"swap_settings": [30, 15]},
            {"swap_settings": {"v": 2}, "setup": "none"},
            {"swap": {"v": 2}},
        ):
            with self.subTest(extra), tempfile.TemporaryDirectory() as tmp:
                self.write(Path(tmp), **extra)
                with self.assertRaises(contestants.ContestantError):
                    contestants.load(Path(tmp), "c")
