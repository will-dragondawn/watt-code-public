"""How many of a library problem's cleared functions an attempt filled in.

The starting tree is the final src_dir (src.tar.gz) with the attempt's patch reversed. A cleared
function is one whose body, after its docstring, is only `pass`; it is filled when the function of
the same file and qualified name in the final tree has any other body. Functions the problem
deleted outright are not counted: their names are only in the reference implementation, which
stays on the judge host.
"""

from __future__ import annotations

import ast
import gzip
import subprocess
import tarfile
import tempfile
import warnings
import zlib
from pathlib import Path


def _bodies(root: Path) -> dict[tuple[str, str], bool]:
    """(file, qualified name) -> whether the body is only `pass`, for every function under root."""
    found: dict[tuple[str, str], bool] = {}

    def walk(node: ast.AST, file: str, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                body = child.body
                if (
                    body
                    and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)
                ):
                    body = body[1:]
                found[(file, prefix + child.name)] = len(body) == 1 and isinstance(
                    body[0], ast.Pass
                )
                walk(child, file, f"{prefix}{child.name}.")
            elif isinstance(child, ast.ClassDef):
                walk(child, file, f"{prefix}{child.name}.")
            else:
                walk(child, file, prefix)

    for path in sorted(root.rglob("*.py")):
        try:
            with warnings.catch_warnings():
                # The model's own invalid escapes are its business here, not this count's.
                warnings.simplefilter("ignore", SyntaxWarning)
                tree = ast.parse(path.read_bytes())
        except SyntaxError:
            continue
        walk(tree, str(path.relative_to(root)), "")
    return found


def filled(folder: Path, src_dir: str) -> dict | None:
    """{"filled": a, "cleared": b} for one attempt folder, or None when there is nothing to count:
    an archive that cannot be read, a patch that does not reverse onto src.tar.gz, or no cleared
    function at all."""
    try:
        before, after = _trees(folder, src_dir)
    except (tarfile.TarError, OSError, EOFError, zlib.error, _NotReversed):
        return None
    cleared = [key for key, stub in before.items() if stub]
    if not cleared:
        return None
    return {
        "filled": sum(1 for key in cleared if after.get(key) is False),
        "cleared": len(cleared),
    }


class _NotReversed(Exception):
    pass


def _trees(folder: Path, src_dir: str) -> tuple[dict, dict]:
    """The function bodies of the starting tree and of the final tree."""
    with tempfile.TemporaryDirectory() as tmp:
        final, start = Path(tmp, "final"), Path(tmp, "start")
        for tree in (final, start):
            tree.mkdir()
            with tarfile.open(folder / "src.tar.gz") as archive:
                archive.extractall(tree, filter="data")
        reversed_ = subprocess.run(
            [
                "git",
                "apply",
                "-R",
                "--allow-empty",
                f"--include={src_dir.rstrip('/')}/*",
                "-",
            ],
            cwd=start,
            input=gzip.decompress((folder / "patch.diff.gz").read_bytes()),
            capture_output=True,
        )
        if reversed_.returncode != 0:
            raise _NotReversed
        return _bodies(start), _bodies(final)
