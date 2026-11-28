"""F4 fixes from the 2026-11-18 review: crashed starts are judged, only definitive verdicts count,
judge-host calls are serialized across processes, remote arguments stay single words, the management
API needs its own key, and repository quotas never exceed what a repository has."""

import gzip
import http.client
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

PARALLEL = True

BENCH = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BENCH))
from watt_bench import panda_link, problem_sets, server, worker  # noqa: E402


class CrashedStart(unittest.TestCase):
    def test_a_dsh_that_did_not_start_leaves_a_result_that_is_judged_as_empty(self):
        run = Path(tempfile.mkdtemp(prefix="run-"))
        self.addCleanup(shutil.rmtree, run, ignore_errors=True)
        folder = run / "results" / "i1" / "x" / "1"
        record = worker.crashed_before_start(
            folder, {"id": "i1", "repo": "o/r"}, "x", 0, "no /connect"
        )
        self.assertEqual(record["ending"], "crashed")
        self.assertEqual(
            worker.read_json(folder / "attempt.json")["crash_reason"], "no /connect"
        )
        self.assertEqual(gzip.decompress((folder / "patch.diff.gz").read_bytes()), b"")
        self.assertEqual(worker.prediction(run, "i1", "x")["model_patch"], "")
        self.assertEqual(
            len(server.attempts(run)), 1
        )  # the page reads it like any attempt


class Verdicts(unittest.TestCase):
    def test_only_resolved_unresolved_and_empty_are_verdicts(self):
        self.assertIs(panda_link.verdict({"resolved_ids": ["a"]}, "a"), True)
        self.assertIs(panda_link.verdict({"unresolved_ids": ["a"]}, "a"), False)
        self.assertIs(panda_link.verdict({"empty_patch_ids": ["a"]}, "a"), False)
        for key in (
            "infra_failure_ids",
            "error_ids",
            "incomplete_ids",
            "ambiguous_failure_ids",
        ):
            with self.assertRaises(RuntimeError):
                panda_link.verdict({key: ["a"], "resolved_ids": []}, "a")


class JudgeHostLock(unittest.TestCase):
    def test_another_process_waits_while_a_judge_host_call_holds_the_lock(self):
        home = Path(tempfile.mkdtemp(prefix="bench-home-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        probe = (
            "import fcntl,sys; f=open(sys.argv[1],'w')\n"
            "try: fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB); print('free')\n"
            "except BlockingIOError: print('busy')"
        )
        saved = panda_link.machine.HOME
        panda_link.machine.HOME = home
        self.addCleanup(setattr, panda_link.machine, "HOME", saved)
        with panda_link._judge_host_lock():
            held = subprocess.run(
                [sys.executable, "-c", probe, str(home / "judge-host.lock")],
                capture_output=True,
                text=True,
            ).stdout.strip()
        after = subprocess.run(
            [sys.executable, "-c", probe, str(home / "judge-host.lock")],
            capture_output=True,
            text=True,
        ).stdout.strip()
        self.assertEqual((held, after), ("busy", "free"))


class RemoteArguments(unittest.TestCase):
    def test_each_argument_stays_one_word_and_repository_names_are_checked(self):
        for arg in ("a b", "x'; touch /tmp/pwned; '", "$(id)", "~/../etc"):
            word = panda_link.remote_arg(arg)
            echoed = subprocess.run(
                ["sh", "-c", f"printf '%s\\n' {word}"],
                capture_output=True,
                text=True,
                env={**os.environ, "HOME": "/home/u"},
            ).stdout
            expected = "/home/u/../etc" if arg.startswith("~/") else arg
            self.assertEqual(echoed, expected + "\n")
        # A unit test must not wait on the real judge-host lock, which a running race holds.
        home = Path(tempfile.mkdtemp(prefix="home-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        saved = panda_link.machine.HOME
        panda_link.machine.HOME = home
        self.addCleanup(setattr, panda_link.machine, "HOME", saved)
        with self.assertRaises(ValueError):
            panda_link.make_problem_set(["psf/requests; id"], 1, 1)


class ManagementKey(unittest.TestCase):
    def test_requests_without_the_key_are_refused(self):
        runs = Path(tempfile.mkdtemp(prefix="runs-"))
        self.addCleanup(shutil.rmtree, runs, ignore_errors=True)

        class H(server.Handler):
            token = "k3y"

        H.runs = runs
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        def call(method, path, cookie=None):
            c = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=10)
            # A body on a GET is never read by the server, which then resets the connection.
            c.request(
                method,
                path,
                body=b"{}" if method == "POST" else None,
                headers={"cookie": cookie} if cookie else {},
            )
            r = c.getresponse()
            r.read()
            return r

        self.assertEqual(call("GET", "/api/runs").status, 401)
        self.assertEqual(call("POST", "/api/runs/x/stop").status, 401)
        self.assertEqual(call("GET", "/?token=wrong").status, 401)
        login = call("GET", "/?token=k3y")
        self.assertEqual(login.status, 303)
        cookie = login.getheader("set-cookie").split(";")[0]
        self.assertIn("HttpOnly", login.getheader("set-cookie"))
        self.assertEqual(call("GET", "/api/runs", cookie).status, 200)


class Quotas(unittest.TestCase):
    def test_a_small_repository_never_gets_more_than_it_has(self):
        self.assertEqual(
            problem_sets.repo_quotas({"a": 1, "b": 9}, 10), {"a": 1, "b": 9}
        )
        self.assertEqual(
            problem_sets.repo_quotas({"a": 1, "b": 2, "c": 9}, 12),
            {"a": 1, "b": 2, "c": 9},
        )
        # Without overflow the old split stands, so earlier problem sets reproduce.
        self.assertEqual(
            problem_sets.repo_quotas({"a": 3, "b": 9}, 6), {"a": 2, "b": 4}
        )


if __name__ == "__main__":
    unittest.main()
