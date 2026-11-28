"""Locate and run the target DSH's TypeScript toolchain.

The plugin package keeps no node_modules of its own: the target checkout named by
WATT_CODE_TARGET_DSH supplies tsc, @types/node and oxlint, so no machine-specific path
is recorded in the repository.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

TARGET_ENV = "WATT_CODE_TARGET_DSH"
ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "packages" / "dsh-plugin"


def target_checkout() -> Path | None:
    """The resolved target checkout, or None when WATT_CODE_TARGET_DSH is unset."""
    value = os.environ.get(TARGET_ENV)
    return Path(value).resolve() if value else None


RUNTIME_MODULES = {
    "@deepseek-ai/cordis": "vendor/cordis",
    "@deepseek-ai/dsh-typert-protocol": "packages/typert/protocol",
    "@deepseek-ai/dsh-subprocess": "packages/subprocess/subprocess",
    "@deepseek-ai/dsh-util-ripgrep": "packages/util/ripgrep",
    "@deepseek-ai/dsh-session": "packages/core/session",
}


def link_runtime_modules(target: Path, package: Path) -> None:
    """Point the plugin's runtime imports at the target checkout's built packages.

    The plugin artifact is loaded from this project tree, so bare imports have to
    resolve through a local node_modules; the links live in the git-ignored
    node_modules and never in a tracked file.
    """
    for name, relative in RUNTIME_MODULES.items():
        source = target / relative
        link = package / "node_modules" / name
        link.parent.mkdir(parents=True, exist_ok=True)
        if link.is_symlink() and link.resolve() == source.resolve():
            continue
        link.unlink(missing_ok=True)
        link.symlink_to(source)


def run_tsc(target: Path, package: Path, *, no_emit: bool) -> int:
    """Build ``package``, or only type-check it when ``no_emit`` is set."""
    compiler = target / "node_modules" / ".bin" / "tsc"
    types = target / "node_modules" / "@types"
    if not compiler.is_file() or not types.is_dir():
        print(f"tsc: {compiler} or {types} is missing", file=sys.stderr)
        return 2
    link_runtime_modules(target, package)
    command = [
        str(compiler),
        "-p",
        str(package / "tsconfig.json"),
        "--typeRoots",
        str(types),
    ]
    if no_emit:
        command.append("--noEmit")
    main_status = subprocess.call(command)
    client = package / "tsconfig.client.json"
    if main_status != 0 or not client.is_file():
        return main_status
    client_command = [
        str(compiler),
        "-p",
        str(client),
        "--typeRoots",
        str(types),
    ]
    if no_emit:
        client_command.append("--noEmit")
    return subprocess.call(client_command)


def link_node_types(target: Path, package: Path) -> None:
    """Point ``package/node_modules/@types/node`` at the target checkout's copy.

    Type-aware oxlint resolves @types/node next to the tsconfig it discovers; the
    link lives in the git-ignored node_modules, never in a tracked file.
    """
    link = package / "node_modules" / "@types" / "node"
    source = target / "node_modules" / "@types" / "node"
    if link.is_symlink() and link.resolve() == source.resolve():
        return
    link.parent.mkdir(parents=True, exist_ok=True)
    link.unlink(missing_ok=True)
    link.symlink_to(source)


def oxlint(target: Path) -> Path:
    """The target checkout's oxlint binary."""
    return target / "node_modules" / ".bin" / "oxlint"
