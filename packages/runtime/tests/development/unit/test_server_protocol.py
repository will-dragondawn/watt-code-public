"""The runtime process: handshake, execute/busy/interrupt/stop and frame rejection.

Every test drives a real spawned runtime over its Unix socket with a temporary
log directory; nothing here uses the host plugin or a real model.
"""

import json
import os
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

PARALLEL = True

SERVER = Path(__file__).resolve().parents[3] / "watt_code_runtime" / "server.py"
RUNNER = Path(__file__).resolve().parent / "helpers" / "runtime_process.py"
TIMEOUT = 15.0


def runtime_id() -> str:
    return f"rt1_{uuid.uuid4()}"


def execution_id() -> str:
    return f"ex1_{uuid.uuid4()}"


DEFAULT_SHOW_MAX_BYTES = 2048
# The session every execute of these tests comes from (service-relay R7).
SESSION_ID = "f2-test-session"


class Client:
    """One control connection speaking JSON Lines.

    Responses are paired by requestId: a completion response may arrive before a
    control response for a later request, so frames that no current wait expects
    are buffered instead of being mistaken for the next reply.
    """

    def __init__(self, socket_path: Path, runtime: str) -> None:
        self.runtime_id = runtime
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(TIMEOUT)
        self.socket.connect(str(socket_path))
        self.reader = self.socket.makefile("rb")
        self.pending: list[dict] = []

    def send_frame(self, frame: dict) -> None:
        self.socket.sendall((json.dumps(frame) + "\n").encode("utf-8"))

    def frame(self, kind: str, request_id: str | None = None, **fields) -> str:
        request_id = request_id or str(uuid.uuid4())
        frame = {
            "v": 7,
            "requestId": request_id,
            "runtimeId": self.runtime_id,
            "type": kind,
        }
        if kind == "execute":
            # Every execute carries the host's per-message limit and the
            # session id; tests that check the fields themselves send raw frames.
            frame["showMaxBytes"] = DEFAULT_SHOW_MAX_BYTES
            frame["sessionId"] = SESSION_ID
            frame["services"] = []
        frame.update(fields)
        self.send_frame(frame)
        return request_id

    def _read(self) -> dict | None:
        line = self.reader.readline()
        if not line:
            return None
        return json.loads(line)

    def recv(self) -> dict | None:
        if self.pending:
            return self.pending.pop(0)
        return self._read()

    def request(self, kind: str, **fields) -> dict:
        request_id = self.frame(kind, **fields)
        return self.expect(
            lambda reply: reply["requestId"] == request_id, f"the {kind} reply"
        )

    def expect(self, predicate, description: str) -> dict:
        for index, reply in enumerate(self.pending):
            if predicate(reply):
                return self.pending.pop(index)
        deadline = time.monotonic() + TIMEOUT
        try:
            while time.monotonic() < deadline:
                reply = self._read()
                if reply is None:
                    raise AssertionError(
                        f"the connection closed before {description}; buffered {self.pending}"
                    )
                if predicate(reply):
                    return reply
                self.pending.append(reply)
        except TimeoutError:
            pass
        raise AssertionError(f"no {description} arrived; buffered {self.pending}")

    def wait_for(self, predicate, description: str) -> dict:
        return self.expect(predicate, description)

    def close(self) -> None:
        try:
            self.reader.close()
        except OSError:
            pass
        try:
            self.socket.close()
        except OSError:
            pass


def no_services(directory: Path) -> Path:
    """The manifest the host writes when no service is registered."""
    path = Path(directory) / "services.json"
    path.write_text(
        '{"v": 2, "runtimeId": "rt1_00000000-0000-4000-8000-000000000000", "services": []}',
        encoding="utf-8",
    )
    return path


class Runtime:
    """One spawned runtime process with its socket and log directory."""

    def __init__(self, root: Path, log_dir: Path | None = None) -> None:
        self.root = root
        self.id = runtime_id()
        self.socket_path = root / f"{self.id}.sock"
        self.log_dir = log_dir or (root / "logs")
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-u",
                str(RUNNER),
                str(root),
                "--runtime-id",
                self.id,
                "--socket",
                str(self.socket_path),
                "--log-dir",
                str(self.log_dir),
                "--services",
                str(no_services(root)),
            ],
            start_new_session=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            self._wait_ready()
        except Exception:
            self.stop()
            raise

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + TIMEOUT
        while True:
            if self.process.poll() is not None:
                stderr = self.process.stderr.read().decode("utf-8", "replace")
                raise RuntimeError(f"the runtime exited before listening: {stderr}")
            # bind() creates the path before listen() makes it connectable.
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                probe.settimeout(max(0, deadline - time.monotonic()))
                try:
                    probe.connect(str(self.socket_path))
                except (FileNotFoundError, ConnectionRefusedError) as error:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("the runtime did not listen on its socket") from error
                else:
                    return
            time.sleep(0.02)

    def stop(self) -> None:
        if self.process.poll() is None:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except OSError:
                self.process.kill()
        self.process.wait(timeout=TIMEOUT)
        for pipe in (self.process.stdout, self.process.stderr):
            if pipe is not None:
                pipe.close()


class RuntimeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.runtime = Runtime(self.root)
        self.addCleanup(self.runtime.stop)

    def connect(self) -> Client:
        client = Client(self.runtime.socket_path, self.runtime.id)
        self.addCleanup(client.close)
        return client

    def handshaken(self) -> Client:
        client = self.connect()
        reply = client.request("hello")
        self.assertEqual(reply["type"], "ok", reply)
        return client

    def assert_rejected(self, client: Client, code: str, closed: bool = True) -> dict:
        reply = client.recv()
        self.assertIsNotNone(reply, "the runtime did not answer the bad frame")
        self.assertEqual(reply["type"], "error", reply)
        self.assertEqual(reply["code"], code, reply)
        if closed:
            self.assertIsNone(client.recv())
        return reply


class ProtocolTest(RuntimeCase):
    def test_the_socket_is_private_and_status_reports_idle(self):
        self.assertEqual(stat.S_IMODE(self.runtime.socket_path.stat().st_mode), 0o600)
        client = self.handshaken()
        reply = client.request("status")
        self.assertEqual(reply["type"], "status")
        self.assertEqual(reply["state"], "idle")
        self.assertIsNone(reply["executionId"])
        self.assertEqual(reply["processGroupId"], os.getpgid(self.runtime.process.pid))

    def test_execute_keeps_variables_and_returns_only_shown_outputs(self):
        client = self.handshaken()
        first = execution_id()
        reply = client.request("execute", executionId=first, code="value = 40")
        self.assertEqual(reply["type"], "result")
        self.assertEqual(reply["executionId"], first)
        self.assertEqual(reply["result"], {"outputs": [], "outcome": {"kind": "ok"}})

        reply = client.request(
            "execute",
            executionId=execution_id(),
            code="print('noise')\nshow_to_llm(value + 2, size=64)",
        )
        self.assertEqual(reply["result"]["outputs"], [{"text": "🔵 [INFO] 42"}])
        self.assertEqual(client.request("status")["state"], "idle")

    def test_a_model_error_returns_a_model_traceback(self):
        client = self.handshaken()
        reply = client.request(
            "execute", executionId=execution_id(), code="raise ValueError('boom')"
        )
        self.assertEqual(reply["result"]["outcome"]["kind"], "model_error")
        self.assertIn("ValueError: boom", reply["result"]["outcome"]["traceback"])

    def test_resource_frames_carry_the_request_and_runtime_id(self):
        client = self.handshaken()
        request_id = client.frame("status")
        reply = client.recv()
        self.assertEqual(reply["requestId"], request_id)
        self.assertEqual(reply["runtimeId"], self.runtime.id)
        self.assertEqual(reply["v"], 7)


class JournalThroughTheRuntimeTest(RuntimeCase):
    def records(self) -> list[dict]:
        path = self.runtime.log_dir / "runtime.jsonl"
        if not path.exists():
            return []
        return [
            json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
        ]

    def wait_for_record(self, predicate, description: str) -> dict:
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            for record in self.records():
                if predicate(record):
                    return record
            time.sleep(0.02)
        self.fail(f"the journal never recorded {description}; saw {self.records()}")

    def test_startup_is_a_null_execution_lifecycle_record(self):
        self.handshaken()
        record = self.wait_for_record(
            lambda entry: entry["kind"] == "lifecycle" and "listening" in entry["text"],
            "the startup lifecycle record",
        )
        self.assertIsNone(record["executionId"])
        self.assertEqual(record["runtimeId"], self.runtime.id)

    def test_the_journal_links_captured_output_to_the_execution(self):
        client = self.handshaken()
        execution = execution_id()
        client.request("execute", executionId=execution, code="print('hello-stdout')")
        stdout = self.wait_for_record(
            lambda entry: entry["kind"] == "stdout" and "hello-stdout" in entry["text"],
            "the captured stdout line",
        )
        self.assertEqual(stdout["executionId"], execution)
        finished = self.wait_for_record(
            lambda entry: (
                entry["kind"] == "lifecycle"
                and entry["text"].startswith("execute finished")
            ),
            "the finish lifecycle record",
        )
        self.assertEqual(finished["executionId"], execution)

    def test_an_internal_error_returns_a_ref_and_logs_the_chain(self):
        client = self.handshaken()
        execution = execution_id()
        reply = client.request(
            "execute",
            executionId=execution,
            code="import output\noutput.bound_log_message(object(), 'x', True)",
        )
        outcome = reply["result"]["outcome"]
        self.assertEqual(outcome["kind"], "internal_error")
        self.assertEqual(outcome["runtimeId"], self.runtime.id)
        self.assertEqual(outcome["executionId"], execution)
        self.assertNotIn("TypeError", json.dumps(reply))
        record = self.wait_for_record(
            lambda entry: entry["kind"] == "internal_error",
            "the internal error record",
        )
        self.assertEqual(record["executionId"], execution)
        self.assertIn("TypeError", record["text"])
        self.assertIn("output.py", record["text"])


class BusyAndInterruptTest(RuntimeCase):
    def test_busy_is_immediate_and_interrupt_keeps_state(self):
        client = self.handshaken()
        client.request("execute", executionId=execution_id(), code="kept = 7")

        long_running = execution_id()
        client.frame("execute", executionId=long_running, code="while True:\n    pass")

        status = client.request("status")
        self.assertEqual(status["state"], "busy")
        self.assertEqual(status["executionId"], long_running)

        busy = client.request("execute", executionId=execution_id(), code="1")
        self.assertEqual(busy["type"], "error")
        self.assertEqual(busy["code"], "BUSY")

        self.assertEqual(
            client.request("interrupt", executionId=long_running)["type"], "ok"
        )
        result = client.wait_for(
            lambda reply: reply["type"] == "result", "the interrupted result"
        )
        self.assertEqual(result["executionId"], long_running)
        self.assertEqual(result["result"]["outcome"], {"kind": "interrupted"})

        reply = client.request(
            "execute", executionId=execution_id(), code="show_to_llm(kept, size=16)"
        )
        self.assertEqual(reply["result"]["outputs"], [{"text": "🔵 [INFO] 7"}])
        self.assertEqual(reply["result"]["outcome"], {"kind": "ok"})

    def test_interrupt_signals_the_child_process_group(self):
        ready = self.root / "child-ready.txt"
        marker = self.root / "child-stopped.txt"
        child_script = self.root / "child.py"
        child_script.write_text(
            "import signal, sys, time\n"
            "def handler(signum, frame):\n"
            "    open(sys.argv[1], 'w').write('stopped')\n"
            "    sys.exit(0)\n"
            "signal.signal(signal.SIGINT, handler)\n"
            "time.sleep(30)\n",
            encoding="utf-8",
        )
        # F2.5 refuses spawning written in cell code, so the child comes from a
        # library the cell imports: such processes share the runtime's group.
        (self.root / "f15_child_library.py").write_text(
            "import subprocess, sys\n"
            "def start(script, marker):\n"
            "    return subprocess.Popen([sys.executable, script, marker])\n",
            encoding="utf-8",
        )
        code = (
            f"import sys\nsys.path.insert(0, {str(self.root)!r})\nimport f15_child_library\n"
            f"child = f15_child_library.start({str(child_script)!r}, {str(marker)!r})\n"
            "show_to_llm(child.pid, size=32)\n"
            f"open({str(ready)!r}, 'w').write('ready')\n"
            "while True:\n    pass\n"
        )
        client = self.handshaken()
        running = execution_id()
        client.frame("execute", executionId=running, code=code)
        deadline = time.monotonic() + TIMEOUT
        while not ready.exists():
            if time.monotonic() > deadline:
                self.fail("the model code never spawned its child")
            time.sleep(0.02)

        self.assertEqual(client.request("interrupt", executionId=running)["type"], "ok")
        result = client.wait_for(
            lambda reply: reply["type"] == "result", "the interrupted result"
        )
        self.assertEqual(result["result"]["outcome"], {"kind": "interrupted"})

        # The handler creates the file before it writes into it: wait for the text.
        deadline = time.monotonic() + TIMEOUT
        while not (marker.exists() and marker.read_text(encoding="utf-8") == "stopped"):
            if time.monotonic() > deadline:
                self.fail("the child process never received SIGINT")
            time.sleep(0.02)

    def test_repeated_interrupts_do_not_end_the_runtime(self):
        client = self.handshaken()
        running = execution_id()
        client.frame("execute", executionId=running, code="while True:\n    pass")
        self.assertEqual(client.request("interrupt", executionId=running)["type"], "ok")
        second = client.request("interrupt", executionId=running)
        self.assertIn(second["type"], ("ok", "error"))
        result = client.wait_for(
            lambda reply: reply["type"] == "result", "the interrupted result"
        )
        self.assertEqual(result["executionId"], running)
        self.assertEqual(result["result"]["outcome"], {"kind": "interrupted"})
        reply = client.request(
            "execute", executionId=execution_id(), code="show_to_llm('alive', size=16)"
        )
        self.assertEqual(reply["result"]["outputs"], [{"text": "🔵 [INFO] alive"}])

    def test_a_late_interrupt_is_refused_and_does_not_hit_the_next_execution(self):
        client = self.handshaken()
        finished = execution_id()
        client.request("execute", executionId=finished, code="a = 1")
        refused = client.request("interrupt", executionId=finished)
        self.assertEqual(refused["type"], "error")
        self.assertEqual(refused["code"], "NOT_ACTIVE")
        reply = client.request(
            "execute", executionId=execution_id(), code="show_to_llm(a, size=16)"
        )
        self.assertEqual(reply["result"]["outcome"], {"kind": "ok"})
        self.assertEqual(reply["result"]["outputs"], [{"text": "🔵 [INFO] 1"}])


class StopTest(RuntimeCase):
    def test_stop_replies_then_exits_zero_and_removes_the_socket(self):
        client = self.handshaken()
        reply = client.request("stop")
        self.assertEqual(reply["type"], "ok")
        self.assertEqual(self.runtime.process.wait(timeout=TIMEOUT), 0)
        self.assertFalse(self.runtime.socket_path.exists())


class FrameRejectionTest(RuntimeCase):
    def test_a_wrong_runtime_id_is_refused_before_handshake(self):
        client = self.connect()
        client.send_frame(
            {"v": 7, "requestId": "r1", "runtimeId": runtime_id(), "type": "hello"}
        )
        self.assert_rejected(client, "IDENTITY_MISMATCH")

    def test_an_unknown_version_is_refused(self):
        client = self.connect()
        client.send_frame(
            {"v": 1, "requestId": "r1", "runtimeId": self.runtime.id, "type": "hello"}
        )
        self.assert_rejected(client, "VERSION_UNSUPPORTED")

    def test_a_non_json_frame_is_refused(self):
        client = self.connect()
        client.send_frame("not a frame")
        self.assert_rejected(client, "BAD_FRAME")

    def test_an_unknown_type_is_refused(self):
        client = self.connect()
        client.send_frame(
            {"v": 7, "requestId": "r1", "runtimeId": self.runtime.id, "type": "resume"}
        )
        self.assert_rejected(client, "BAD_FRAME")

    def test_an_unknown_field_is_refused(self):
        client = self.connect()
        client.send_frame(
            {
                "v": 7,
                "requestId": "r1",
                "runtimeId": self.runtime.id,
                "type": "hello",
                "extra": True,
            }
        )
        self.assert_rejected(client, "BAD_FRAME")

    def test_the_first_frame_must_be_hello(self):
        client = self.connect()
        client.send_frame(
            {"v": 7, "requestId": "r1", "runtimeId": self.runtime.id, "type": "status"}
        )
        self.assert_rejected(client, "BAD_FRAME")

    def test_a_large_invalid_frame_still_fails_json_validation(self):
        client = self.connect()
        client.socket.sendall(b"{" + b" " * (1024 * 1024 + 10) + b"\n")
        self.assert_rejected(client, "BAD_FRAME")

    def test_a_duplicate_request_id_is_refused(self):
        client = self.connect()
        request_id = client.frame("hello")
        self.assertEqual(client.recv()["type"], "ok")
        client.frame("status", request_id=request_id)
        self.assert_rejected(client, "BAD_FRAME")

    def test_execute_requires_a_list_of_service_names_and_exact_fields(self):
        client = self.handshaken()
        base = {
            "v": 7,
            "runtimeId": self.runtime.id,
            "type": "execute",
            "executionId": execution_id(),
            "sessionId": SESSION_ID,
            "showMaxBytes": DEFAULT_SHOW_MAX_BYTES,
            "code": "ran_bad_cell = True",
        }
        for fields in ({}, {"services": "beta"}, {"services": [1]}, {"services": [], "extra": True}):
            with self.subTest(fields=fields):
                request_id = str(uuid.uuid4())
                client.send_frame({**base, **fields, "requestId": request_id})
                reply = client.recv()
                self.assertEqual((reply["requestId"], reply["code"]), (request_id, "BAD_FRAME"))
        reply = client.request(
            "execute", executionId=execution_id(), code="assert 'ran_bad_cell' not in globals()"
        )
        self.assertEqual(reply["result"]["outcome"], {"kind": "ok"})

    def test_a_bad_value_keeps_the_connection_usable(self):
        client = self.handshaken()
        reply = client.request("execute", executionId=execution_id(), code=123)
        self.assertEqual(reply["type"], "error")
        self.assertEqual(reply["code"], "BAD_FRAME")
        reply = client.request(
            "execute", executionId=execution_id(), code="show_to_llm(1, size=16)"
        )
        self.assertEqual(reply["result"]["outcome"], {"kind": "ok"})


class StartupTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_an_unwritable_log_directory_fails_loudly(self):
        log_dir = self.root / "logs"
        log_dir.mkdir()
        log_dir.chmod(0o500)
        self.addCleanup(log_dir.chmod, 0o700)
        running_id = runtime_id()
        process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-u",
                str(RUNNER),
                str(self.root),
                "--runtime-id",
                running_id,
                "--socket",
                str(self.root / f"{running_id}.sock"),
                "--log-dir",
                str(log_dir),
                "--services",
                str(no_services(self.root)),
            ],
            start_new_session=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            _, stderr = process.communicate(timeout=TIMEOUT)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        self.assertNotEqual(process.returncode, 0)
        self.assertIn(
            "cannot open the log directory", stderr.decode("utf-8", "replace")
        )
        self.assertFalse((self.root / "control.sock").exists())

    def test_an_invalid_runtime_id_is_a_usage_error(self):
        done = subprocess.run(
            [
                sys.executable,
                "-I",
                "-u",
                str(SERVER),
                "--runtime-id",
                "rt1_not-a-uuid",
                "--socket",
                str(self.root / "control.sock"),
                "--log-dir",
                str(self.root),
                "--services",
                str(no_services(self.root)),
            ],
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
        )
        self.assertEqual(done.returncode, 2)
        self.assertIn("invalid runtime id", done.stderr)


if __name__ == "__main__":
    unittest.main()
