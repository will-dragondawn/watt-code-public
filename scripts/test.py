#!/usr/bin/env python3
"""The project's single test entry.

Order matters: the convention check runs first, so an unmarked or misplaced
test file fails the run before any test executes. The plugin is built next when
its compiler is available, so the tests that load ``dist/`` run against this
source, never a stale build. The default selection is unit only; integration
files enter only through an explicit ``--tag``, and ``--skip-unit`` then leaves
the unit files out.

Every file runs in its own process. Files declaring ``PARALLEL = True`` run
concurrently; files declaring ``SERIAL_REASON`` run one at a time after them.
A failing file's whole output is shown; ``--verbose`` shows every file's.

Every file also gets its own empty ``TMPDIR``. A file that leaves anything in
it fails, naming what it left; the entry removes the directory either way.

Exit codes: 0 = every selected test passed (skips count as passes), 1 = a test
failed or errored or the build failed, 2 = convention problem or usage
error.
"""

import argparse
import ast
import concurrent.futures
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import build_client  # noqa: E402  (needs the sys.path entry above)
import check_bench_boundary  # noqa: E402  (needs the sys.path entry above)
import check_public_text  # noqa: E402  (needs the sys.path entry above)
import check_test_conventions  # noqa: E402  (needs the sys.path entry above)
import ts_toolchain  # noqa: E402  (needs the sys.path entry above)

TAGS = ("target-dsh", "relay-slow", "live-llm", "panda")
# relay-slow (one 310 s scenario) also needs this variable set to 1: a tag
# alone is too easy to pass along with the others.
RELAY_SLOW_ENV = "WATT_CODE_RUN_RELAY_SLOW"
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


MAX_WORKERS = 8
# Each file's TMPDIR lives under /tmp: the default macOS temp dir
# (/var/folders/...) makes a test's <dir>/wc/<runtime id>.sock exceed the
# 103-byte Unix socket limit.
TMP_BASE = "/tmp"
# Per-user tool caches the target DSH's node tooling would otherwise put in
# each file's TMPDIR: the native-addon cache keeps its usual place, and tsx
# (which cannot move its cache) compiles without one.
TOOL_CACHES = {
    "NARB_NATIVE_CACHE_DIR": os.path.join(
        tempfile.gettempdir(),
        f"node-addon-native-custom-loader-{os.getuid()}",
        "native-cache",
    ),
    "TSX_DISABLE_CACHE": "1",
}


def _declared(path: Path, name: str) -> object:
    """The file's module-level constant ``name``; the convention check validates the markers."""
    for node in ast.parse(path.read_text(encoding="utf-8"), filename=str(path)).body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == name
            and isinstance(node.value, ast.Constant)
        ):
            return node.value.value
    return None


def _declared_requires(path: Path) -> str | None:
    value = _declared(path, "REQUIRES")
    return value if isinstance(value, str) else None


def collect(root: Path, tags: list[str], skip_unit: bool = False) -> list[Path]:
    """The test files this run selects, in path order."""
    unit_directories = [
        root / "tests" / "acceptance" / "unit",
        root / "bench" / "tests" / "unit",
    ]
    unit_directories.extend(
        sorted((root / "packages").glob("*/tests/development/unit"))
    )
    files: list[Path] = []
    if not skip_unit:
        for directory in unit_directories:
            files.extend(sorted(directory.rglob("test_*.py")))
    if tags:
        integration = sorted(
            [
                *(root / "tests" / "acceptance" / "integration").rglob("test_*.py"),
                *(root / "bench" / "tests" / "integration").rglob("test_*.py"),
            ]
        )
        files.extend(path for path in integration if _declared_requires(path) in tags)
    return sorted(set(files))


def _load_module(root: Path, path: Path):
    name = "watt_code_test." + re.sub(
        r"[^0-9A-Za-z_]",
        "_",
        path.relative_to(root).with_suffix("").as_posix().replace("/", "."),
    )
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def build(root: Path) -> int:
    """Build the plugin (tsc emit + client bundle) when the target compiler is available.

    The target checkout supplies tsc (WATT_CODE_TARGET_DSH); without it, or without
    the package (as in the entry's own sample trees), the build is skipped like
    any other missing dependency, and the tests that need ``dist/`` skip. A tree
    other than this repository (``--root``) is only type-checked: the client
    bundler writes into this repository's package.
    """
    package = root / "packages" / "dsh-plugin"
    if not (package / "tsconfig.json").is_file():
        return 0
    target = ts_toolchain.target_checkout()
    if target is None:
        print(
            "build: WATT_CODE_TARGET_DSH is not set; skipping the plugin build",
            file=sys.stderr,
        )
        return 0
    if package.resolve() != ts_toolchain.PACKAGE.resolve():
        return 0 if ts_toolchain.run_tsc(target, package, no_emit=True) == 0 else 1
    if ts_toolchain.run_tsc(target, package, no_emit=False) != 0:
        return 1
    return 0 if build_client.main() == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the project tests through the single entry."
    )
    parser.add_argument(
        "--root",
        default=str(REPOSITORY_ROOT),
        help="repository root (default: this repository)",
    )
    parser.add_argument(
        "--tag",
        action="append",
        default=[],
        choices=TAGS,
        help="opt in to the integration files declaring this REQUIRES tag (repeatable)",
    )
    parser.add_argument(
        "--list-files", action="store_true", help="print the selection and stop"
    )
    parser.add_argument(
        "--skip-unit",
        action="store_true",
        help="with --tag: run only the tagged integration files",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="unittest verbosity 2, and every file's output",
    )
    parser.add_argument("--run-file", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if args.run_file is not None:
        return run_file(root, root / args.run_file, args.verbose)
    if args.skip_unit and not args.tag:
        parser.error("--skip-unit needs --tag")
    if "relay-slow" in args.tag and os.environ.get(RELAY_SLOW_ENV) != "1":
        parser.error(
            f"--tag relay-slow waits 310 s and runs only when the owner asks for it by name; "
            f"then: {RELAY_SLOW_ENV}=1 python3 scripts/test.py --tag relay-slow --skip-unit"
        )

    problems = (
        check_test_conventions.check(root)
        + check_bench_boundary.problems(root)
        + check_public_text.problems(root)
    )
    if problems:
        for problem in problems:
            print(f"problem: {problem}", file=sys.stderr)
        return 2

    files = collect(root, args.tag, args.skip_unit)
    for path in files:
        print(path.relative_to(root).as_posix())
    if args.list_files or not files:
        return 0
    if build(root) != 0:
        return 1

    return run_files(root, files, args.verbose)


def run_file(root: Path, path: Path, verbose: bool) -> int:
    """Child mode: run one already selected file in this process."""
    suite = unittest.TestLoader().loadTestsFromModule(_load_module(root, path))
    result = unittest.TextTestRunner(verbosity=2 if verbose else 1).run(suite)
    return 0 if result.wasSuccessful() else 1


def _remove(directory: Path) -> str | None:
    """Remove a directory this run made; the path and reason when it cannot be removed.

    A test may leave subdirectories without owner read or write permission. Each
    pass gives the owner access back to whatever stopped it, so the next pass
    gets further; a few passes reach a directory that could not even be listed.
    """
    errors: list[str] = []

    def restore_owner_access(function, name: str, error: BaseException) -> None:
        errors.append(f"{name}: {error}")
        if isinstance(error, PermissionError):
            for target in (os.path.dirname(name), name):
                try:
                    if os.path.isdir(target) and not os.path.islink(target):
                        os.chmod(target, 0o700)
                except OSError:
                    pass

    for _ in range(5):
        errors.clear()
        shutil.rmtree(directory, onexc=restore_owner_access)
        if not os.path.lexists(directory):
            return None
    return errors[-1] if errors else f"{directory}: still present"


def _left_in(tmpdir: Path) -> list[str]:
    """What a file left in its TMPDIR; a TMPDIR the test removed itself left nothing."""
    try:
        return sorted(entry.name for entry in tmpdir.iterdir())
    except FileNotFoundError:
        return []


def _run_child(root: Path, path: Path, verbose: bool, tmpdir: Path) -> dict:
    relative = path.relative_to(root).as_posix()
    command = [sys.executable, str(Path(__file__).resolve()), "--root", str(root)]
    command += ["--run-file", relative, *(["--verbose"] if verbose else [])]
    tmpdir.mkdir()
    started = time.monotonic()
    # A test may print bytes that are not UTF-8; they must not stop the runner.
    done = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, **TOOL_CACHES, "TMPDIR": f"{tmpdir}/"},
    )
    output = done.stdout + done.stderr
    # A problem checking or removing this file's TMPDIR fails this file only.
    try:
        left = _left_in(tmpdir)
    except OSError as error:
        left = [f"<cannot list: {error}>"]
    if left:
        output += (
            f"left in TMPDIR (the test must remove what it makes): {', '.join(left)}\n"
        )
    try:
        stuck = _remove(tmpdir)
    except OSError as error:
        stuck = str(error)
    if stuck is not None:
        output += f"cannot remove TMPDIR: {stuck}\n"
    ran = re.search(r"^Ran (\d+) tests?", done.stderr, re.M)
    skipped = re.search(r"skipped=(\d+)", done.stderr)
    return {
        "file": relative,
        "seconds": time.monotonic() - started,
        # A file that never reached its summary (import error, crash) is a failure.
        "ok": done.returncode == 0 and ran is not None and not left and stuck is None,
        "tests": int(ran.group(1)) if ran else 0,
        "skipped": int(skipped.group(1)) if skipped else 0,
        "output": output,
    }


def run_files(root: Path, files: list[Path], verbose: bool) -> int:
    """Run each file in its own process: the PARALLEL ones concurrently, then the serial ones."""
    started = time.monotonic()
    parallel = [path for path in files if _declared(path, "PARALLEL") is True]
    serial = [path for path in files if path not in parallel]
    workers = max(1, min(MAX_WORKERS, os.cpu_count() or 1))
    results: list[dict] = []

    def report(result: dict) -> None:
        results.append(result)
        status = "ok" if result["ok"] else "FAILED"
        line = f"{status:6} {result['seconds']:6.1f}s {result['tests']:4d} tests  {result['file']}"
        print(line, file=sys.stderr)
        if verbose or not result["ok"]:
            print(result["output"].rstrip("\n"), file=sys.stderr)

    base = Path(tempfile.mkdtemp(prefix="wct-", dir=TMP_BASE))
    tmpdirs = {path: base / str(index) for index, path in enumerate(files)}
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            for future in concurrent.futures.as_completed(
                [
                    pool.submit(_run_child, root, path, verbose, tmpdirs[path])
                    for path in parallel
                ]
            ):
                report(future.result())
        for path in serial:
            report(_run_child(root, path, verbose, tmpdirs[path]))
    finally:
        stuck = _remove(base)
        if stuck is not None:
            print(f"cannot remove this run's temp directory: {stuck}", file=sys.stderr)

    total = sum(result["tests"] for result in results)
    skipped = sum(result["skipped"] for result in results)
    failed = [result["file"] for result in results if not result["ok"]]
    elapsed = time.monotonic() - started
    print("-" * 70, file=sys.stderr)
    print(
        f"Ran {total} test{'' if total == 1 else 's'} in {elapsed:.3f}s",
        file=sys.stderr,
    )
    print(file=sys.stderr)
    if failed or stuck is not None:
        print(f"FAILED (files={len(failed)})", file=sys.stderr)
        for name in failed:
            print(f"  {name}", file=sys.stderr)
        return 1
    print(f"OK (skipped={skipped})" if skipped else "OK", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
