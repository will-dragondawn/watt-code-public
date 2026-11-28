"""F2 AC-4 unit: interrupts and timeouts end the command's group, the runtime lives on.

The tests run the real Server SIGINT handler in this process and deliver real
SIGINTs from a helper thread, the same signal the runtime receives in
production.
"""

import inspect
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402

shell = f2_shell.shell


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_dead(pid: int, seconds: float = 2.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not alive(pid):
            return True
        time.sleep(0.02)
    return not alive(pid)


def read_pid(path: Path, seconds: float = 5.0) -> int:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        text = path.read_text().strip() if path.exists() else ""
        if text:
            return int(text)
        time.sleep(0.02)
    raise AssertionError(f"{path} never got a pid")


class F2Ac4ShCancelUnit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="f2-ac4-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.server = f2_shell.server(str(self.root))
        previous = signal.signal(signal.SIGINT, self.server._on_sigint)
        self.addCleanup(signal.signal, signal.SIGINT, previous)

    def interrupt_after(self, *delays: float, when: Path | None = None) -> None:
        def fire():
            if when is not None:
                read_pid(when)
            start = time.monotonic()
            for delay in delays:
                time.sleep(max(0.0, start + delay - time.monotonic()))
                os.kill(os.getpid(), signal.SIGINT)

        threading.Thread(target=fire, daemon=True).start()

    def group_command(self, ignore_term: bool) -> str:
        trap = "trap '' TERM; " if ignore_term else ""
        return f"{trap}echo $$ > bash.pid; sleep 30 & echo $! > child.pid; wait"

    def test_interrupt_ends_bash_and_its_group_and_keeps_variables(self):
        self.interrupt_after(0.1, when=self.root / "child.pid")
        started = time.monotonic()
        result = f2_shell.run(
            self.server, f"kept = 42\nsh({self.group_command(False)!r})"
        )
        elapsed = time.monotonic() - started
        self.assertEqual(result["outcome"], {"kind": "interrupted"})
        for name in ("bash.pid", "child.pid"):
            self.assertTrue(wait_dead(read_pid(self.root / name)), name)
        self.assertLess(
            elapsed, 2.5, "a group that obeys SIGTERM must not wait the full grace"
        )
        self.assertEqual(
            f2_shell.run(self.server, "show_to_llm(kept, size=8)")["outputs"],
            [{"text": "🔵 [INFO] 42"}],
        )

    def test_a_group_ignoring_sigterm_is_killed_after_the_grace(self):
        self.interrupt_after(0.1, when=self.root / "child.pid")
        started = time.monotonic()
        result = f2_shell.run(self.server, f"sh({self.group_command(True)!r})")
        elapsed = time.monotonic() - started
        self.assertEqual(result["outcome"], {"kind": "interrupted"})
        self.assertGreaterEqual(elapsed, shell.GRACE_SECONDS)
        self.assertLess(elapsed, shell.GRACE_SECONDS + 3)
        for name in ("bash.pid", "child.pid"):
            self.assertTrue(wait_dead(read_pid(self.root / name)), name)

    def test_repeated_interrupts_during_cleanup_do_not_cut_it_short(self):
        self.interrupt_after(0.1, 0.8, 1.6, 2.4, when=self.root / "child.pid")
        result = f2_shell.run(self.server, f"sh({self.group_command(True)!r})")
        self.assertEqual(result["outcome"], {"kind": "interrupted"})
        for name in ("bash.pid", "child.pid"):
            self.assertTrue(wait_dead(read_pid(self.root / name)), name)
        time.sleep(0.2)  # any stray signal has landed by now
        self.assertEqual(f2_shell.run(self.server, "x = 1")["outcome"], {"kind": "ok"})

    def test_an_interrupt_during_spawn_still_kills_the_new_child(self):
        spawned: list[int] = []
        real = shell.subprocess.Popen

        class SignalOnSpawn(real):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                spawned.append(self.pid)
                os.kill(os.getpid(), signal.SIGINT)  # arrives inside the guard

        shell.subprocess.Popen = SignalOnSpawn
        self.addCleanup(setattr, shell.subprocess, "Popen", real)
        result = f2_shell.run(self.server, "sh('sleep 30')")
        self.assertEqual(result["outcome"], {"kind": "interrupted"})
        self.assertTrue(wait_dead(spawned[0]))

    def test_sigterm_then_sigkill_both_before_the_reap(self):
        events: list[str] = []
        real_killpg = shell.os.killpg
        real_popen = shell.subprocess.Popen

        def killpg(pgid, signum):
            if signum:
                events.append(signal.Signals(signum).name)
            return real_killpg(pgid, signum)

        class Recorded(real_popen):
            def _record(self):
                if self.returncode is not None and "reaped" not in events:
                    events.append("reaped")

            def poll(self):
                value = super().poll()
                self._record()
                return value

            def wait(self, timeout=None):
                try:
                    return super().wait(timeout)
                finally:
                    self._record()

        shell.os.killpg = killpg
        shell.subprocess.Popen = Recorded
        self.addCleanup(setattr, shell.os, "killpg", real_killpg)
        self.addCleanup(setattr, shell.subprocess, "Popen", real_popen)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.server.cell.namespace["sh"]("trap '' TERM; sleep 30", timeout=0.3)
        self.assertEqual(events, ["SIGTERM", "SIGKILL", "reaped"])


class F2Ac4ShTimeoutUnit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="f2-ac4t-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.server = f2_shell.server(str(self.root))
        self.sh = self.server.cell.namespace["sh"]

    def test_timeout_raises_timeout_expired_with_partial_output(self):
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            self.sh(
                "echo partial; echo half >&2; echo $$ > bash.pid; sleep 30", timeout=0.5
            )
        self.assertLess(time.monotonic() - started, 2.5)
        error = caught.exception
        self.assertEqual(
            (error.cmd, error.timeout),
            ("echo partial; echo half >&2; echo $$ > bash.pid; sleep 30", 0.5),
        )
        self.assertEqual((error.stdout, error.stderr), ("partial\n", "half\n"))
        self.assertTrue(wait_dead(read_pid(self.root / "bash.pid")))

    def test_model_code_catches_it_and_uncaught_it_is_visible(self):
        caught = f2_shell.run(
            self.server,
            "import subprocess\ntry:\n    sh('sleep 5', timeout=0.2)\nexcept subprocess.TimeoutExpired as e:\n    show_to_llm(e.timeout, size=16)",
        )
        self.assertEqual(caught["outputs"], [{"text": "🔵 [INFO] 0.2"}])
        uncaught = f2_shell.run(self.server, "sh('sleep 5', timeout=0.2)")
        self.assertEqual(uncaught["outcome"]["kind"], "model_error")
        self.assertIn("timed out after 0.2 seconds", uncaught["outcome"]["traceback"])

    def test_the_timeout_value_is_kept_as_given(self):
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            self.sh("sleep 5", timeout=1)
        self.assertIs(type(caught.exception.timeout), int)
        self.assertIn("timed out after 1 seconds", str(caught.exception))

    def test_default_none_and_invalid_values(self):
        self.assertEqual(inspect.signature(self.sh).parameters["timeout"].default, 120)
        self.assertEqual(self.sh("sleep 0.2; echo done", timeout=None).stdout, "done\n")
        for bad in ("0", "-1", "float('nan')", "float('inf')", "'1'", "True"):
            result = f2_shell.run(self.server, f"sh('true', timeout={bad})")
            self.assertEqual(result["outcome"]["kind"], "model_error", bad)
            self.assertIn("sh(timeout=...)", result["outcome"]["traceback"], bad)


if __name__ == "__main__":
    unittest.main()
