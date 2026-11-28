#!/usr/bin/env python3
"""Build the browser half of the plugin as one `__ModuleLoader__` registration.

The target DSH compiles client plugins with tsdown inside its own workspace. This
package is outside that workspace, so the same artifact is produced in two small
steps: type-check/emit CommonJS with the target's tsc, then wrap the reachable
internal modules in one loader factory. Bare imports (react) are delegated to the
loader-provided `require`, which is the module table.
"""

from __future__ import annotations

import posixpath
import re
import sys
from pathlib import Path

import ts_toolchain

PACKAGE = ts_toolchain.PACKAGE
OUT = PACKAGE / "dist" / ".client"
BUNDLE = PACKAGE / "dist" / "client.js"
MODULE_ID = "watt-code-dsh-plugin"
REQUIRE = re.compile(r'require\("([^"]+)"\)')
PROJECT = PACKAGE / "tsconfig.client.json"


def _compile(target: Path) -> int:
    compiler = target / "node_modules" / ".bin" / "tsc"
    return __import__("subprocess").call([str(compiler), "-p", str(PROJECT)])


def _module_id(path: Path) -> str:
    return "/" + path.relative_to(OUT).as_posix()


def _collect(entry: Path, modules: dict[str, str]) -> None:
    module_id = _module_id(entry)
    if module_id in modules:
        return
    source = entry.read_text(encoding="utf-8")

    def redirect(match: re.Match[str]) -> str:
        specifier = match.group(1)
        if specifier.startswith("."):
            resolved = posixpath.normpath(
                posixpath.join(posixpath.dirname(module_id), specifier)
            )
            return f'__req("{resolved}")'
        return f'__req("{specifier}")'

    rewritten = REQUIRE.sub(redirect, source)
    modules[module_id] = rewritten
    for specifier in REQUIRE.findall(source):
        if not specifier.startswith("."):
            continue
        resolved = posixpath.normpath(
            posixpath.join(posixpath.dirname(module_id), specifier)
        )
        target = OUT / resolved.lstrip("/")
        if not target.is_file():
            raise SystemExit(
                f"build-client: internal module {resolved} was not emitted"
            )
        _collect(target, modules)


def main() -> int:
    target = ts_toolchain.target_checkout()
    if target is None:
        print(
            "build-client: set WATT_CODE_TARGET_DSH to the recorded target checkout",
            file=sys.stderr,
        )
        return 2
    ts_toolchain.link_runtime_modules(target, PACKAGE)
    if _compile(target) != 0:
        return 1
    modules: dict[str, str] = {}
    _collect(OUT / "client" / "index.js", modules)
    body = ",".join(
        f'"{module_id}":function(module,exports,__req){{{source}}}'
        for module_id, source in modules.items()
    )
    bundle = (
        f'window.__ModuleLoader__.load({{id:"{MODULE_ID}",factory:(externalRequire)=>{{'
        f"const __modules={{{body}}};const __cache={{}};"
        "function __req(id){if(Object.prototype.hasOwnProperty.call(__modules,id)){"
        "if(!Object.prototype.hasOwnProperty.call(__cache,id)){const module={exports:{}};"
        "__cache[id]=module;__modules[id](module,module.exports,__req)}"
        "return __cache[id].exports}"
        "return externalRequire(id)}"
        'return __req("/client/index.js")}})'
    )
    BUNDLE.parent.mkdir(parents=True, exist_ok=True)
    BUNDLE.write_text(bundle + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
