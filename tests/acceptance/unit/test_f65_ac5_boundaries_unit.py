"""F6.5 AC-5 / R1 (the offline part): what the service's code may not import.

The moved reading code no longer uses langchain, and the service and the
runtime are two programs: neither imports the other, and the plugin's source
does not name the service's package.
"""

import ast
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
SERVICE = ROOT / "packages" / "semantic-service"
RUNTIME = ROOT / "packages" / "runtime" / "watt_code_runtime"


def imported(directory: Path) -> set[str]:
    """The top-level names of every absolute import in the directory's Python files."""
    names: set[str] = set()
    for path in directory.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names.add((node.module or "").split(".")[0])
    return names


class Boundaries(unittest.TestCase):
    def test_the_reading_code_does_not_import_langchain(self) -> None:
        names = imported(SERVICE / "semantic_service")
        self.assertEqual({name for name in names if name.startswith("lang")}, set())
        self.assertIn("openai", names)

    def test_the_service_and_the_runtime_do_not_import_each_other(self) -> None:
        runtime_modules = {path.stem for path in RUNTIME.glob("*.py")}
        service = imported(SERVICE / "semantic_service") | imported(SERVICE / "baseline")  # fmt: skip
        self.assertEqual(service & (runtime_modules | {"watt_code_runtime"}), set())
        self.assertNotIn("semantic_service", imported(RUNTIME))

    def test_the_plugin_source_does_not_name_the_service_package(self) -> None:
        for path in (ROOT / "packages" / "dsh-plugin" / "src").rglob("*.ts"):
            self.assertNotIn("semantic_service", path.read_text(encoding="utf-8"), path)

    def test_the_lock_file_has_no_langchain(self) -> None:
        lock = (SERVICE / "requirements.lock").read_text(encoding="utf-8")
        self.assertNotIn("langchain", lock)


if __name__ == "__main__":
    unittest.main()
