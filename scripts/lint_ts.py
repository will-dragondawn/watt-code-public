#!/usr/bin/env python3
"""Run the target DSH's oxlint over the plugin sources with this repository's rules."""

from __future__ import annotations

import os
import subprocess
import sys

import ts_toolchain


def main() -> int:
    target = ts_toolchain.target_checkout()
    if target is None:
        print(
            "oxlint: set WATT_CODE_TARGET_DSH to the recorded target checkout",
            file=sys.stderr,
        )
        return 2
    ts_toolchain.link_node_types(target, ts_toolchain.PACKAGE)
    oxlint = ts_toolchain.oxlint(target)
    # oxlint finds its type-aware companion `tsgolint` on PATH; it lives next
    # to oxlint in the target checkout's node_modules/.bin.
    env = {
        **os.environ,
        "PATH": os.pathsep.join([str(oxlint.parent), os.environ.get("PATH", "")]),
    }
    return subprocess.call(
        [
            str(oxlint),
            "--config",
            str(ts_toolchain.ROOT / ".oxlintrc.json"),
            str(ts_toolchain.PACKAGE / "src"),
        ],
        env=env,
    )


if __name__ == "__main__":
    raise SystemExit(main())
