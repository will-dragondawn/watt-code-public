"""F4 AC-5 / R4 unit: contestant patches stay within plugin add/remove; runs stay out of temp areas."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

BENCH = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BENCH))
from watt_bench import contestants, snapshot  # noqa: E402


class Contestants(unittest.TestCase):
    def test_shipped_contestants_load_and_render(self):
        native = contestants.load(BENCH / "contestants", "dsh-native")
        watt = contestants.load(BENCH / "contestants", "watt-code")
        self.assertEqual((native.setup, native.goal_after_prompt), ("none", True))
        self.assertEqual((watt.setup, watt.goal_after_prompt), ("watt-runtime", False))
        rendered = json.loads(
            watt.render_patch(
                Path("/runs/r 1/snapshot"), "/py/python3.14", "/Users/x/.dsh"
            )
        )
        host = next(e for e in rendered if "insert" in e)["insert"][0]
        self.assertEqual(
            host["name"], "/runs/r 1/snapshot/packages/dsh-plugin/dist/host.js"
        )
        self.assertEqual(
            host["config"], {"python": "/py/python3.14", "oldHome": "/Users/x/.dsh"}
        )
        for c in (native, watt):
            disabled = {
                e["id"] for e in json.loads(c.patch_template) if e.get("disabled")
            }
            self.assertLessEqual(
                {
                    "tool-web",
                    "web-search-deepseek",
                    "web-fetch-http",
                    "web-deepseek-api",
                },
                disabled,
            )

    def test_config_overrides_and_model_entries_are_refused(self):
        for entries in (
            [{"id": "agent-preset-registry", "config": {"default": "x"}}],
            [{"id": "llm-deepseek", "disabled": True}],
            [{"id": "compaction-basic", "disabled": True}],
            [{"insert": [{"id": "my-model", "name": "@x/model-router"}]}],
            [{"insert": [{"id": "x", "name": "y", "extra": 1}]}],
            {"id": "tool-web", "disabled": True},
        ):
            with self.assertRaises(contestants.ContestantError, msg=entries):
                contestants.check_patch(entries, "test")


class Snapshot(unittest.TestCase):
    def test_temp_areas_are_refused(self):
        for path in (
            tempfile.gettempdir(),
            "/tmp/watt-bench/runs",
            "/private/var/folders/x/runs",
        ):
            with self.assertRaises(snapshot.SnapshotError):
                snapshot.refuse_temp(Path(path))
        self.assertEqual(
            snapshot.refuse_temp(Path.home() / "watt-bench" / "runs"),
            Path.home() / "watt-bench" / "runs",
        )

    def test_version_marks_uncommitted_changes(self):
        repo = Path(tempfile.mkdtemp(prefix="snap-"))
        self.addCleanup(shutil.rmtree, repo, ignore_errors=True)
        git = lambda *a: subprocess.run(
            ["git", "-C", str(repo), *a], check=True, capture_output=True
        )  # noqa: E731
        git("init", "-q")
        (repo / "a").write_text("1")
        git("add", "a")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c")
        self.assertFalse(snapshot.version(repo)["dirty"])
        (repo / "a").write_text("2")
        self.assertFalse(snapshot.version(repo)["dirty"])  # outside the code paths
        (repo / "packages").mkdir()
        (repo / "packages" / "x.py").write_text("x")
        self.assertTrue(snapshot.version(repo)["dirty"])


if __name__ == "__main__":
    unittest.main()
