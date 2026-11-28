"""Provider plugins come from machine configuration and are the same for every contestant."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from watt_bench import machine, providers  # noqa: E402

PLUGIN = {
    "id": "llm-example",
    "package": "example-provider",
    "entry": "lib/index.js",
    "model_providers": ["example"],
    "config": {"providers": ["example"]},
    "state": "plugins/example",
    "settings_file": "settings.json",
    "settings": {"tools": {"web_search": False}},
}


def provider_home(root: Path, logged_in: bool = True) -> dict:
    home = root / "provider-home"
    package = home / "profiles" / "providers" / "node_modules" / "example-provider"
    package.mkdir(parents=True)
    (package / "package.json").write_text('{"version": "1.2.3"}')
    (home / "plugins" / "example").mkdir(parents=True)
    if logged_in:
        (home / "plugins" / "example" / "auth.json").write_text("{}")
    config_file = root / "providers.json"
    config_file.write_text(
        json.dumps(
            {
                "v": 1,
                "home": str(home),
                "profile": "providers",
                "models": [],
                "plugins": [PLUGIN],
            }
        )
    )
    return providers.load(config_file)


class Providers(unittest.TestCase):
    def test_no_file_means_no_plugins(self):
        config = providers.load(Path("/nonexistent/providers.json"))
        self.assertEqual(providers.needed(config, "example/x"), [])

    def test_unknown_version_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "providers.json"
            path.write_text('{"v": 2}')
            with self.assertRaises(providers.ProviderError):
                providers.load(path)

    def test_only_the_model_provider_plugins_are_needed(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = provider_home(Path(tmp))
            self.assertEqual(providers.needed(config, "example/m1"), [PLUGIN])
            self.assertEqual(
                providers.needed(config, "deepseek-official/deepseek-flash"), []
            )

    def test_snapshot_records_version_and_writes_the_tool_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = provider_home(Path(tmp))
            dest = Path(tmp) / "run" / "providers"
            versions = providers.snapshot(config, [PLUGIN], dest)
            self.assertEqual(
                versions,
                [
                    {
                        "id": "llm-example",
                        "package": "example-provider",
                        "version": "1.2.3",
                    }
                ],
            )
            self.assertTrue(
                (dest / "node_modules" / "example-provider" / "package.json").exists()
            )
            settings = Path(config["home"]) / "plugins" / "example" / "settings.json"
            self.assertEqual(json.loads(settings.read_text()), PLUGIN["settings"])

    def test_snapshot_refuses_without_login(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = provider_home(Path(tmp), logged_in=False)
            with self.assertRaises(providers.ProviderError):
                providers.snapshot(config, [PLUGIN], Path(tmp) / "run")

    def test_contestant_state_links_to_the_provider_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = provider_home(Path(tmp))
            home = Path(tmp) / "homes" / "a"
            providers.link_state(config, [PLUGIN], home)
            self.assertEqual(
                os.readlink(home / "plugins" / "example"),
                str(Path(config["home"]) / "plugins" / "example"),
            )
            entry = providers.patch_entries([PLUGIN], Path("/run/snapshot/providers"))[
                0
            ]["insert"][0]
            self.assertEqual(
                entry["name"],
                "/run/snapshot/providers/node_modules/example-provider/lib/index.js",
            )


class Machine(unittest.TestCase):
    def test_target_dsh_must_be_set_and_be_a_checkout(self):
        saved = os.environ.pop("WATT_CODE_TARGET_DSH", None)
        try:
            with self.assertRaises(RuntimeError):
                machine.target_dsh()
            with tempfile.TemporaryDirectory() as tmp:
                os.environ["WATT_CODE_TARGET_DSH"] = tmp
                with self.assertRaises(RuntimeError):
                    machine.target_dsh()
        finally:
            os.environ.pop("WATT_CODE_TARGET_DSH", None)
            if saved is not None:
                os.environ["WATT_CODE_TARGET_DSH"] = saved


if __name__ == "__main__":
    unittest.main()
