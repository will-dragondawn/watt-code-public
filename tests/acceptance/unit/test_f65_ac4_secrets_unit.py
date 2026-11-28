"""F6.5 AC-4: the service never carries its credential out (refusal test of invariant 2).

The config file holds a fake key. After a successful ``ask``, one of every
error, one with unread parts, one with a failed reading step and a cancelled
one, the key is in none of what the service wrote: results, error texts,
``usage.jsonl``, stdout, stderr. It is in the Authorization header the provider
received, so the test cannot pass by never using the key. The body of a
provider's error response is held to the same rule. The runtime's side of the
scan (environment, arguments, protocol, logs) is in the target-DSH test.
"""

import asyncio
import json
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "packages" / "semantic-service" / "tests"))
import environment  # noqa: E402

environment.enter()

import stack  # noqa: E402

QUESTION = "What is the needle value?"
PROVIDER_TEXT = "PROVIDER-BODY-SENTINEL-91c2"
BODY = json.dumps({"error": {"message": f"quota of org {PROVIDER_TEXT} exceeded"}})
SCRIPT = {"answers": {QUESTION: "the value is needle-42"}, "needles": {QUESTION: "needle-42"}}  # fmt: skip


class Scan(unittest.TestCase):
    def finish(self, running: stack.Stack, results: list[object]) -> list[dict]:
        """Stop the service and scan everything it wrote; returns the provider's log."""
        log = running.provider_log()
        self.assertGreater(len(log), 0)
        for entry in log:
            self.assertEqual(entry["authorization"], f"Bearer {stack.KEY}")
        usage = (running.directory / "usage.jsonl").read_text()
        stdout, stderr = running.stop()
        written = {"results": json.dumps(results), "usage.jsonl": usage, "stdout": stdout, "stderr": stderr}  # fmt: skip
        for place, text in written.items():
            for secret in (stack.KEY, PROVIDER_TEXT):
                self.assertNotIn(secret, text, place)
        return log

    def test_success_every_refusal_and_unread_parts(self) -> None:
        rules = [{"kind": "skim", "contains": "DROP-THIS-PART", "status": 429, "body": BODY}]  # fmt: skip
        running = stack.Stack({**SCRIPT, "rules": rules}, max_input_bytes=400_000)
        self.addCleanup(running.stop)
        root = running.root
        good = running.write("good.txt", stack.numbered(40, {7: "the needle-42 line"}))
        partial = running.write(
            "partial.txt", stack.numbered(9000, {2: "DROP-THIS-PART", 8000: "needle-42"})
        )  # fmt: skip
        (root / "image.png").write_bytes(b"\xff\xfe\x00")
        (root / "empty.txt").write_text("")
        (root / "secret.txt").write_text("x")
        (root / "secret.txt").chmod(0)
        running.write("huge.txt", "x" * 500_000)
        tools, meta = asyncio.run(stack.mcp_http.list_tools(running.address))
        results: list[object] = [tools, meta]
        asks = [
            ([good], "answered"),
            ([partial], "partial"),
            (["relative.txt"], "not an absolute path"),
            ([f"{root}/missing.txt"], "does not exist"),
            ([str(root)], "not a regular file"),
            ([f"{root}/image.png"], "not valid UTF-8"),
            ([good, good], "repeats"),
            ([f"{root}/secret.txt"], "cannot be read"),
            ([f"{root}/empty.txt"], "are empty"),
            ([f"{root}/huge.txt"], "over the 400000-byte limit"),
        ]
        for paths, expected in asks:
            result = running.ask(QUESTION, paths)
            results.append(result)
            if result["isError"]:
                self.assertIn(expected, stack.error_text(result))
            else:
                self.assertEqual(result["structuredContent"]["status"], expected)
        self.assertEqual(len(running.usage()), len(asks))
        self.finish(running, results)

    def test_a_provider_error_on_every_request(self) -> None:
        running = stack.Stack({**SCRIPT, "rules": [{"status": 500, "body": BODY}]})
        self.addCleanup(running.stop)
        result = running.ask(QUESTION, [running.write("a.txt", "the needle-42 line\n")])
        self.assertIn("no usable response", stack.error_text(result))
        self.finish(running, [result])

    def test_a_provider_error_on_the_close_read_only(self) -> None:
        running = stack.Stack({**SCRIPT, "rules": [{"kind": "leaf", "status": 400, "body": BODY}]})  # fmt: skip
        self.addCleanup(running.stop)
        # Several chunks, so that the skims succeed before the close read fails.
        path = running.write("a.txt", stack.numbered(9000, {10: "the needle-42 line"}))
        result = running.ask(QUESTION, [path])
        answer = result["structuredContent"]
        self.assertEqual(
            (answer["status"], answer["answer"], answer["citations"], answer["gaps"]),
            ("partial", "", [], ["a reading step failed; the answer may be incomplete"]),
        )  # fmt: skip
        log = self.finish(running, [result])
        self.assertEqual(sorted({entry["kind"] for entry in log}), ["leaf", "skim"])

    def test_a_cancelled_ask(self) -> None:
        running = stack.Stack({**SCRIPT, "delay": 1.0})
        self.addCleanup(running.stop)
        path = running.write("a.txt", "the needle-42 line\n")
        with self.assertRaises(TimeoutError):
            running.ask(QUESTION, [path], timeout=0.5)
        time.sleep(1)
        self.assertEqual([line["ending"] for line in running.usage()], ["disconnected"])
        self.finish(running, [])


class Startup(unittest.TestCase):
    VALID = {"base_url": "http://127.0.0.1:1", "model": "m", "api_key": stack.KEY, "context_window": 40_000}  # fmt: skip

    def refused(self, config: str | None) -> str:
        """Start on a directory with this config file (none when None); its stderr."""
        with tempfile.TemporaryDirectory() as directory:
            if config is not None:
                (Path(directory) / "config.toml").write_text(config)
            done = subprocess.run(
                [sys.executable, "-m", "semantic_service", "--dir", directory, "--port", "0"],
                capture_output=True, text=True, cwd=environment.PACKAGE, timeout=30,
            )  # fmt: skip
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertNotIn(stack.KEY, done.stderr)
        return done.stderr

    def test_a_missing_required_key_refuses_to_start(self) -> None:
        values = {key: value for key, value in self.VALID.items() if key != "model"}
        self.assertIn("lacks required keys: model", self.refused(stack.toml(values)))

    def test_an_unknown_key_refuses_to_start(self) -> None:
        text = self.refused(stack.toml({**self.VALID, "timeout": 30, "locate": True}))
        self.assertIn("has unknown keys: locate, timeout", text)

    def test_a_wrong_type_or_broken_file_refuses_to_start(self) -> None:
        text = self.refused(stack.toml({**self.VALID, "context_window": "1000000"}))
        self.assertIn("context_window must be an integer", text)
        self.assertIn("is not valid TOML", self.refused(f'api_key = "{stack.KEY}\n'))
        self.assertIn("is too small", self.refused(stack.toml({**self.VALID, "context_window": 100})))  # fmt: skip

    def test_a_missing_file_or_directory_prints_the_sample(self) -> None:
        self.assertIn('base_url = "https://api.deepseek.com/beta"', self.refused(None))
        done = subprocess.run(
            [sys.executable, "-m", "semantic_service", "--dir", "/nonexistent/semantic"],
            capture_output=True, text=True, cwd=environment.PACKAGE, timeout=30,
        )  # fmt: skip
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertIn("does not exist", done.stderr)
        self.assertIn("context_window = 1000000", done.stderr)


class LoopbackOnly(unittest.TestCase):
    def test_the_port_is_closed_on_a_non_loopback_address(self) -> None:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            # No packet is sent: connecting a UDP socket only picks the local address.
            probe.connect(("192.0.2.1", 9))
            address = probe.getsockname()[0]
        except OSError:
            self.skipTest("this machine has no non-loopback address")
        finally:
            probe.close()
        if address.startswith("127."):
            self.skipTest("this machine has no non-loopback address")
        running = stack.Stack(SCRIPT)
        self.addCleanup(running.stop)
        port = int(running.url.rsplit(":", 1)[1].split("/")[0])
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
        with self.assertRaises(OSError):
            socket.create_connection((address, port), timeout=2).close()

    def test_no_option_changes_the_address(self) -> None:
        done = subprocess.run(
            [sys.executable, "-m", "semantic_service", "--help"],
            capture_output=True, text=True, cwd=environment.PACKAGE, timeout=30,
        )  # fmt: skip
        self.assertNotIn("host", done.stdout.lower())


class Invariant(unittest.TestCase):
    def test_invariant_2_has_the_agreed_sentence(self) -> None:
        text = (ROOT / "docs" / "invariants.zh.md").read_text(encoding="utf-8")
        self.assertIn(
            "本项目的工具服务（语义服务）可以从服务目录里自己的配置文件读取凭据；这些凭据不得出现在 runtime 的环境、"
            "启动参数和协议里，也不得出现在服务自己写出的内容里（报错、缺口说明、日志、用量记录、协议元数据）。",
            text,
        )


if __name__ == "__main__":
    unittest.main()
