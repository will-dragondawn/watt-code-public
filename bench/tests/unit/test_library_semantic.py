"""bench-library-tasks AC-5 unit: the semantic service's cost per attempt, its start from a copied
config, and the refusal to run without it."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from watt_bench import machine, metrics, semantic  # noqa: E402

PROMPT_MS = 1_795_000_000_400  # 0.4 s into its second


def at(ms: int) -> str:
    import datetime

    return datetime.datetime.fromtimestamp(ms // 1000, datetime.UTC).isoformat(
        timespec="seconds"
    )


def row(ms: int, path: str = "/w/repo/notes.md", **usage) -> dict:
    return {
        "v": 1,
        "at": at(ms),
        "ending": "returned",
        "files": [{"path": path, "sections": None}],
        "input_tokens": 100,
        "cache_read_tokens": 40,
        "output_tokens": 7,
        "wall_ms": 1500,
        **usage,
    }


class UsageBetween(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "usage.jsonl"

    def write(self, *rows: dict) -> None:
        self.path.write_text("".join(json.dumps(r) + "\n" for r in rows))

    def test_only_rows_in_the_window_count_and_the_prompt_second_is_in(self):
        ended = PROMPT_MS + 600_000
        self.write(
            row(PROMPT_MS - 1000),  # the second before the prompt: out
            row(PROMPT_MS),  # the prompt's own second, recorded before its 0.4 s: in
            row(PROMPT_MS + 60_000, "/home/x/watt-code/runtimes/r1/swapped-out.txt"),
            row(ended, input_tokens=1, cache_read_tokens=None),  # the last second: in
            row(ended + 1000),  # after the end: out
        )
        self.assertEqual(
            semantic.usage_between(self.path, PROMPT_MS, ended),
            {
                "calls": 3,
                "input_tokens": 201,
                "cache_read_tokens": 80,
                "output_tokens": 21,
                "wall_ms": 4500,
                "swapped_out_calls": 1,
            },
        )

    def test_no_file_is_no_use(self):
        self.assertEqual(semantic.usage_between(self.path, 0, 2**62)["calls"], 0)

    def test_attempt_metrics_carry_it_only_when_asked(self):
        self.write(row(PROMPT_MS + 5000))
        with_service = metrics.attempt_metrics(
            [], [], PROMPT_MS, PROMPT_MS + 9000, self.path
        )
        self.assertEqual(with_service["semantic"]["calls"], 1)
        self.assertIsNone(
            metrics.attempt_metrics([], [], PROMPT_MS, PROMPT_MS + 9000)["semantic"]
        )


FAKE_SERVICE = """\
import sys, time
print("http://127.0.0.1:1/mcp", flush=True)
time.sleep(60)
"""


class Service(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.config = root / "config"
        self.config.mkdir()
        (self.config / "config.toml").write_text(
            'model = "reader-x"\napi_key = "sk-sentinel"\n'
        )
        self.run = root / "run"
        package = (
            self.run / "snapshot" / "packages" / "semantic-service" / "semantic_service"
        )
        package.mkdir(parents=True)
        (package / "__main__.py").write_text(FAKE_SERVICE)
        patch = mock.patch.object(machine, "semantic_python", lambda: sys.executable)
        patch.start()
        self.addCleanup(patch.stop)

    def test_starts_from_a_private_copy_and_stops(self):
        service = semantic.SemanticService()
        self.addCleanup(service.stop)
        self.assertEqual(service.start(self.run, self.config), "http://127.0.0.1:1/mcp")
        copy = self.run / "semantic" / "config.toml"
        self.assertEqual(copy.read_bytes(), (self.config / "config.toml").read_bytes())
        self.assertEqual(stat.S_IMODE(copy.stat().st_mode), 0o600)
        self.assertEqual(service.reading_model(), "reader-x")
        pid = service.process.pid
        command = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True
        ).stdout
        self.assertIn(str(self.run), command)  # an interrupted run finds it by this
        self.assertEqual(os.getpgid(pid), pid)
        service.stop()
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_registers_under_the_name_semantic(self):
        service = semantic.SemanticService()
        service.url = "http://127.0.0.1:9/mcp"
        dsh = mock.Mock()
        service.register(dsh)
        dsh.manage.assert_called_once_with(
            {
                "v": 2,
                "method": "addService",
                "defaultOn": True,
                "name": "semantic",
                "url": "http://127.0.0.1:9/mcp",
                "headers": [],
            }
        )

    def test_a_service_that_exits_is_an_error(self):
        main = (
            self.run
            / "snapshot"
            / "packages"
            / "semantic-service"
            / "semantic_service"
            / "__main__.py"
        )
        main.write_text("import sys; sys.exit(2)\n")
        with self.assertRaisesRegex(semantic.SemanticError, "did not start"):
            semantic.SemanticService().start(self.run, self.config)

    def test_no_configured_directory_is_refused(self):
        with mock.patch.object(machine, "SEMANTIC_DIR", ""):
            with self.assertRaisesRegex(
                semantic.SemanticError, "WATT_BENCH_SEMANTIC_DIR"
            ):
                semantic.config_dir()
        with mock.patch.object(machine, "SEMANTIC_DIR", str(self.run)):
            with self.assertRaisesRegex(semantic.SemanticError, "no config.toml"):
                semantic.config_dir()
        with mock.patch.object(machine, "SEMANTIC_DIR", str(self.config)):
            self.assertEqual(semantic.config_dir(), self.config)


if __name__ == "__main__":
    unittest.main()
