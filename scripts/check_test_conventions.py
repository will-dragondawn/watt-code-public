#!/usr/bin/env python3
"""Check the project's test conventions.

* tests live in ``tests/acceptance/{unit,integration}/``,
  ``packages/<package>/tests/development/unit/`` or ``bench/tests/{unit,integration}/``; any other directory holding
  ``test_*.py`` files is rejected;
* every test file declares either module-level ``PARALLEL = True`` or
  ``SERIAL_REASON = "<reason>"`` (exactly one, reason non-empty);
* integration files declare ``REQUIRES = "target-dsh"``, ``"relay-slow"``, ``"live-llm"`` or ``"panda"``;
  unit files declare no ``REQUIRES`` (the skip itself is the test's job);
* test code makes temporary files under the ``TMPDIR`` the entry gives each
  file (``tempfile``, ``os.tmpdir()``): a call that creates a file or directory
  must not get a hardcoded ``/tmp`` path, since the entry fails a file that
  leaves anything in its ``TMPDIR`` and ``/tmp`` would slip past that check.
  A ``/tmp`` string that is only data (an assertion, a fake cwd) is allowed.
  The check reads one line at a time, so a path held in a variable or split
  over lines is not seen.

``check(root)`` returns the problems so tests can assert them; the CLI prints
them and exits 1, or exits 0 when the tree is clean.
"""

import argparse
import ast
import os
import re
import sys
from pathlib import Path

VALID_DIRECTORIES = (
    re.compile(r"^tests/acceptance/unit$"),
    re.compile(r"^tests/acceptance/integration$"),
    re.compile(r"^packages/[^/]+/tests/development/unit$"),
    re.compile(r"^bench/tests/unit$"),
    re.compile(r"^bench/tests/integration$"),
)
REQUIRES_VALUES = ("target-dsh", "relay-slow", "live-llm", "panda")
IGNORED_DIRECTORIES = {"__pycache__", "node_modules"}
TEST_TREES = ("tests", "packages/*/tests", "bench/tests")
SOURCE_SUFFIXES = (".py", ".mjs", ".mts", ".js", ".ts")
# A /tmp path as a string literal: "/tmp", "/tmp/...", '/tmp...', `/tmp...`.
_TMP_LITERAL = r"""['"`]/tmp(?:/[^'"`]*)?['"`]"""
# Calls that make a file or directory at a path they are given, in Python and
# Node. A /tmp literal among their arguments is a write outside the entry's
# TMPDIR; the same literal elsewhere (an assertion, a fake cwd) is only data.
_MAKERS = (
    r"mkdtemp|mkstemp|TemporaryDirectory|NamedTemporaryFile|TemporaryFile"
    r"|SpooledTemporaryFile|mkdir|makedirs|copy|copy2|copyfile|copytree|move"
    r"|symlink|link|rename"
    r"|mkdtempSync|mkdirSync|writeFileSync|appendFileSync|openSync"
    r"|createWriteStream|copyFileSync|cpSync|symlinkSync|linkSync|renameSync"
    r"|mkdtempDisposableSync|writeFile|appendFile|cp"
)
HARDCODED_TMP = (
    # tempfile.mkdtemp(dir="/tmp"), os.makedirs("/tmp/x"), mkdirSync('/tmp/x') ...
    re.compile(
        rf"(?<![\w.])(?:\w+\.)*(?:{_MAKERS})\s*\((?:[^()]|\([^()]*\))*?(?:[\w.]+\(\s*)*{_TMP_LITERAL}"
    ),
    # open("/tmp/x", "w"): open counts only with a mode that writes.
    re.compile(rf"""\bopen\s*\(\s*{_TMP_LITERAL}\s*,\s*['"][^'"]*[wax+]"""),
    # Path("/tmp/x").mkdir(), Path("/tmp") / "x" ... .write_text(...)
    re.compile(
        rf"Path\(\s*{_TMP_LITERAL}\s*\)(?:\s*/\s*[^.\n]+?)*\s*\."
        r"(?:mkdir|touch|write_text|write_bytes|open|symlink_to|hardlink_to)\s*\("
    ),
)


def _is_test_file(name: str) -> bool:
    return name.startswith("test_") and name.endswith(".py")


def test_files(root: Path) -> list[Path]:
    """Every ``test_*.py`` file under ``root``, skipping tool/VCS directories."""
    found: list[Path] = []
    for directory, subdirectories, filenames in os.walk(root):
        subdirectories[:] = sorted(
            name
            for name in subdirectories
            if not name.startswith(".") and name not in IGNORED_DIRECTORIES
        )
        found.extend(
            Path(directory) / name for name in sorted(filenames) if _is_test_file(name)
        )
    return found


def _module_markers(path: Path) -> dict[str, ast.expr]:
    """Module-level PARALLEL / SERIAL_REASON / REQUIRES values by name."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    markers: dict[str, ast.expr] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id in (
                "PARALLEL",
                "SERIAL_REASON",
                "REQUIRES",
            ):
                markers[target.id] = value
    return markers


def _string_value(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _marker_problems(relative: str, markers: dict[str, ast.expr]) -> list[str]:
    problems: list[str] = []
    parallel = markers.get("PARALLEL")
    serial = markers.get("SERIAL_REASON")

    if parallel is None and serial is None:
        problems.append(
            f'{relative}: missing PARALLEL = True or SERIAL_REASON = "<reason>"'
        )
    elif parallel is not None and serial is not None:
        problems.append(
            f"{relative}: declare either PARALLEL = True or SERIAL_REASON, not both"
        )
    elif parallel is not None:
        if not (isinstance(parallel, ast.Constant) and parallel.value is True):
            problems.append(f"{relative}: PARALLEL must be the literal True")
    else:
        reason = _string_value(serial) if serial is not None else None
        if reason is None or not reason.strip():
            problems.append(f"{relative}: SERIAL_REASON must be a non-empty string")

    requires = markers.get("REQUIRES")
    is_integration = relative.startswith(
        ("tests/acceptance/integration/", "bench/tests/integration/")
    )
    if is_integration:
        if requires is None:
            problems.append(
                f'{relative}: integration test must declare REQUIRES = "target-dsh", "relay-slow", "live-llm" or "panda"'
            )
        elif _string_value(requires) not in REQUIRES_VALUES:
            problems.append(
                f'{relative}: REQUIRES must be "target-dsh", "relay-slow", "live-llm" or "panda"'
            )
    elif requires is not None:
        problems.append(f"{relative}: unit test must not declare REQUIRES")
    return problems


def _hardcoded_tmp_problems(root: Path) -> list[str]:
    problems: list[str] = []
    for pattern in TEST_TREES:
        for tree in sorted(root.glob(pattern)):
            for directory, subdirectories, filenames in os.walk(tree):
                subdirectories[:] = sorted(
                    name for name in subdirectories if name not in IGNORED_DIRECTORIES
                )
                for name in sorted(filenames):
                    if not name.endswith(SOURCE_SUFFIXES):
                        continue
                    path = Path(directory) / name
                    text = path.read_text(encoding="utf-8", errors="replace")
                    for number, line in enumerate(text.splitlines(), 1):
                        if any(pattern.search(line) for pattern in HARDCODED_TMP):
                            relative = path.relative_to(root).as_posix()
                            problems.append(
                                f"{relative}:{number}: temporary directory under a hardcoded /tmp;"
                                " use tempfile / os.tmpdir() so it lands in the entry's TMPDIR"
                            )
    return problems


def check(root: Path) -> list[str]:
    """Return the convention problems under ``root`` (empty means clean)."""
    root = Path(root)
    files = test_files(root)
    problems: list[str] = []

    directories: dict[str, list[str]] = {}
    for path in files:
        directories.setdefault(path.parent.relative_to(root).as_posix(), []).append(
            path.name
        )
    for directory, names in sorted(directories.items()):
        if not any(pattern.match(directory) for pattern in VALID_DIRECTORIES):
            problems.append(
                f"illegal test directory: {directory or '.'} (files: {', '.join(names)})"
            )

    for path in files:
        relative = path.relative_to(root).as_posix()
        try:
            markers = _module_markers(path)
        except SyntaxError as error:
            problems.append(f"{relative}: cannot parse module markers ({error.msg})")
            continue
        problems.extend(_marker_problems(relative, markers))
    problems.extend(_hardcoded_tmp_problems(root))
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the project test conventions.")
    parser.add_argument(
        "--root", default=".", help="repository root (default: current directory)"
    )
    args = parser.parse_args(argv)
    root = Path(args.root)
    problems = check(root)
    for problem in problems:
        print(f"problem: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"test conventions: {len(test_files(root))} test files ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
