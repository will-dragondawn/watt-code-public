"""Model-provider plugins shared by every contestant of a run ($WATT_BENCH_HOME/providers.json).

The file is machine configuration and is not in the repository; its format is
in bench/README.md. A model that DSH does not ship needs a provider plugin and
its login state. Both live in one
persistent provider home on this machine. A run that uses such a model
snapshots the plugin with its dependencies into the run directory, inserts it
into every contestant's profile with the same configuration, and links each
contestant's plugin state directory to the provider home, so token refreshes
land in one place. The plugin's own tool switches are written there as
always off (for example no hosted web search). Contestant patches
still may not touch models; this setup belongs to the run, not to a
contestant.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from watt_bench import machine


class ProviderError(ValueError):
    pass


def load(path: Path = machine.PROVIDERS) -> dict:
    """The provider configuration; no file means no provider plugins."""
    if not path.exists():
        return {"v": 1, "home": "", "profile": "", "models": [], "plugins": []}
    config = json.loads(path.read_text(encoding="utf-8"))
    if config.get("v") != 1:
        raise ProviderError(f"{path}: unknown version")
    config["home"] = str(Path(os.path.expanduser(config["home"])))
    return config


def needed(config: dict, model: str) -> list[dict]:
    """The plugins a run on this model needs: those serving the model's provider."""
    provider = model.split("/", 1)[0]
    return [
        plugin for plugin in config["plugins"] if provider in plugin["model_providers"]
    ]


def snapshot(config: dict, plugins: list[dict], dest: Path) -> list[dict]:
    """Copy the provider profile's node_modules into dest; versions of the needed plugins, for run.json."""
    home = Path(config["home"])
    modules = home / "profiles" / config["profile"] / "node_modules"
    versions = []
    for plugin in plugins:
        manifest = modules / plugin["package"] / "package.json"
        if not manifest.exists():
            raise ProviderError(
                f"{plugin['package']} is not installed in {modules.parent}"
            )
        state = home / plugin["state"]
        if not (state / "auth.json").exists():
            raise ProviderError(
                f"no login state at {state}: log in once in the provider home"
            )
        versions.append(
            {
                "id": plugin["id"],
                "package": plugin["package"],
                "version": json.loads(manifest.read_text())["version"],
            }
        )
    if plugins:
        shutil.copytree(modules, dest / "node_modules", symlinks=True)
        for plugin in plugins:
            # The run's tool policy, written where every contestant's linked state reads it.
            settings = home / plugin["state"] / plugin["settings_file"]
            settings.write_text(
                json.dumps(plugin["settings"], indent=1), encoding="utf-8"
            )
    return versions


def patch_entries(plugins: list[dict], snapshot_dir: Path) -> list[dict]:
    return [
        {
            "insert": [
                {
                    "id": plugin["id"],
                    "name": str(
                        snapshot_dir
                        / "node_modules"
                        / plugin["package"]
                        / plugin["entry"]
                    ),
                    "config": plugin["config"],
                }
            ]
        }
        for plugin in plugins
    ]


def link_state(config: dict, plugins: list[dict], dsh_home: Path) -> None:
    """Point the contestant home's plugin state directories at the provider home."""
    for plugin in plugins:
        link = dsh_home / plugin["state"]
        link.parent.mkdir(parents=True, exist_ok=True)
        if not link.is_symlink():
            os.symlink(Path(config["home"]) / plugin["state"], link)
