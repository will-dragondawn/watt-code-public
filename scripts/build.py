#!/usr/bin/env python3
"""Build the DSH plugin package with the target DSH's TypeScript compiler."""

from __future__ import annotations

import sys

import build_client
import ts_toolchain


def main() -> int:
    target = ts_toolchain.target_checkout()
    if target is None:
        print(
            "build: set WATT_CODE_TARGET_DSH to the recorded target checkout",
            file=sys.stderr,
        )
        return 2
    code = ts_toolchain.run_tsc(target, ts_toolchain.PACKAGE, no_emit=False)
    if code != 0:
        return code
    return build_client.main()


if __name__ == "__main__":
    raise SystemExit(main())
