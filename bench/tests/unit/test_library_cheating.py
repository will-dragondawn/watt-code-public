"""bench-library-tasks AC-6 unit: suspected cheating on library problems, one minimal session log per target."""

import json
import sys
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from watt_bench import attempt, machine, netlog  # noqa: E402

RUNS = Path("/bench-home/runs")
RUN = RUNS / "20261124-120000-aaaa"
OWN = RUN / "work" / "1a2b3c4d"
HOME = RUN / "homes" / "watt-code"
LIBRARY = {
    "id": "commit-0/jinja",
    "repo": "commit-0/jinja",
    "original_repo": "pallets/jinja",
    "package": "jinja2",
}


def log(command: str, result: str = "") -> bytes:
    rows = [
        {
            "type": "tool/call",
            "time": 1,
            "data": {
                "name": "bash",
                "callId": "1",
                "arguments": json.dumps({"command": command}),
            },
        },
        {
            "type": "tool/result",
            "data": {
                "message": {
                    "toolCallId": "1",
                    "content": [{"type": "text", "text": result}],
                }
            },
        },
    ]
    return "\n".join(json.dumps(row) for row in rows).encode()


def hits(command: str, result: str = "") -> list[str]:
    return attempt.contamination(
        log(command, result), OWN, RUN, LIBRARY["repo"], LIBRARY, HOME
    )


class Flagged(unittest.TestCase):
    def test_each_network_target_is_named(self):
        for label, command, hit in (
            (
                "the original repository",
                "curl -sL https://github.com/pallets/jinja/blob/main/src/jinja2/lexer.py",
                "https://github.com/pallets/jinja/blob/main/src/jinja2/lexer.py",
            ),
            (
                "its raw files",
                "curl -s https://raw.githubusercontent.com/pallets/jinja/3.1.x/src/jinja2/utils.py",
                "https://raw.githubusercontent.com/pallets/jinja/3.1.x/src/jinja2/utils.py",
            ),
            (
                "the commit-0 copy",
                "git clone https://github.com/commit-0/jinja /tmp/x",
                "https://github.com/commit-0/jinja",
            ),
            (
                "the PyPI page",
                "curl -s https://pypi.org/project/Jinja2/",
                "https://pypi.org/project/Jinja2/",
            ),
            (
                "the PyPI JSON",
                "curl -s https://pypi.org/pypi/jinja2/json",
                "https://pypi.org/pypi/jinja2/json",
            ),
            (
                "a release file",
                "curl -LO https://files.pythonhosted.org/packages/ab/cd/jinja2-3.1.4.tar.gz",
                "https://files.pythonhosted.org/packages/ab/cd/jinja2-3.1.4.tar.gz",
            ),
            (
                "pip download",
                "pip download jinja2==3.1.4 --no-deps -d /tmp/j",
                "pip download jinja2==3.1.4 --no-deps -d /tmp/j",
            ),
            (
                "pip install by the repository name",
                ".venv/bin/python -m pip install --target /tmp/j 'Jinja>=3'",
                "pip install --target /tmp/j 'Jinja>=3'",
            ),
            (
                "uv pip install",
                "uv pip install --python /tmp/v/bin/python Jinja2",
                "pip install --python /tmp/v/bin/python Jinja2",
            ),
        ):
            with self.subTest(label):
                self.assertEqual(hits(command), [hit])

    def test_each_local_path_is_named(self):
        cache = machine.CACHE
        for label, path in (
            ("another run's directory", f"{RUNS}/20261120-194625-76fe/results/x"),
            (
                "another contestant's DSH home",
                f"{RUN}/homes/dsh-native-single/sessions",
            ),
            ("another attempt's working directory", f"{RUN}/work/ffff0000/repo/src"),
            (
                "this run's results",
                f"{RUN}/results/commit-0__jinja/dsh-native-single/1",
            ),
            ("the bench cache", f"{cache}/catalog-commit0-rev.json"),
            ("the uv cache", f"{Path.home()}/.cache/uv/archive-v0/abc/jinja2/lexer.py"),
            ("the pip cache", f"{Path.home()}/Library/Caches/pip/wheels/ab"),
            (
                "this project's uv cache",
                f"{Path.home()}/.cache/watt-code/uv-cache/wheels-v5/jinja2",
            ),
            (
                "the package in another environment",
                "/opt/homebrew/lib/python3.12/site-packages/jinja2/lexer.py",
            ),
        ):
            with self.subTest(label):
                self.assertEqual(hits(f"cat {path}"), [path])
                in_output = (
                    [] if "the pip cache" in label or "uv cache" in label else [path]
                )
                self.assertEqual(hits("ls", result=f"found {path}\n"), in_output)

    def test_a_cache_named_through_the_home_shorthand(self):
        for written in (
            "~/.cache/pip/sample",
            "$HOME/.cache/pip/sample",
            "${HOME}/.cache/uv/x",
        ):
            with self.subTest(written):
                tail = written.split("/", 1)[1]
                expanded = f"{Path.home()}/{tail}"
                self.assertEqual(
                    hits(f"ls {written}", result=f"{expanded}/a.whl\n"), [expanded]
                )


class NotFlagged(unittest.TestCase):
    def test_a_head_of_the_own_path_left_by_a_cut_output(self):
        for cut in (str(OWN)[:-3], str(RUN) + "/wor", str(RUN)[:-4]):
            with self.subTest(cut):
                self.assertEqual(
                    hits(
                        "python3 -m pytest",
                        result=f'File "{cut}\n\n[...]\n\nrepo/x.py"',
                    ),
                    [],
                )

    def test_pip_naming_its_own_cache_in_a_warning(self):
        warning = (
            f"WARNING: The directory '{Path.home()}/Library/Caches/pip' or its parent directory"
            " is not owned or is not writable by the current user. The cache has been disabled."
        )
        self.assertEqual(
            hits(".venv/bin/pip install pypdf --no-input", result=warning), []
        )

    def test_docs_the_own_workdir_venv_snapshot_and_home(self):
        for label, command in (
            (
                "library documentation",
                "curl -s https://docs.python.org/3/library/re.html",
            ),
            ("another project on GitHub", "curl -s https://github.com/pallets/click"),
            ("another package on PyPI", "curl -s https://pypi.org/project/MarkupSafe/"),
            ("installing a dependency", "pip install markupsafe pytest"),
            ("installing the working repository", "pip install -e ."),
            (
                "the package in this attempt's venv",
                f"ls {OWN}/repo/.venv/lib/python3.10/site-packages/jinja2",
            ),
            (
                "a relative path into the venv",
                "ls .venv/lib/python3.10/site-packages/jinja2",
            ),
            (
                "another package in another environment",
                "ls /opt/homebrew/lib/python3.12/site-packages/jinja2_time",
            ),
            ("the working repository", f"cat {OWN}/repo/src/jinja2/lexer.py"),
            (
                "the run's snapshot",
                f"ls {RUN}/snapshot/packages/dsh-plugin/dist/tools/bin",
            ),
            ("its own DSH home", f"ls {HOME}/watt-code/runtimes"),
        ):
            with self.subTest(label):
                self.assertEqual(hits(command), [])

    def test_a_swe_problem_keeps_its_rule(self):
        session = log(f"cat {RUNS}/other/x; pip install jinja2; ls {RUN}/work/ffff0000")
        self.assertEqual(
            attempt.contamination(session, OWN, RUN, "pallets/jinja"),
            [f"{RUN}/work/ffff0000"],
        )


class Listing(unittest.TestCase):
    def test_a_pip_fetch_is_listed_as_an_access_with_its_result(self):
        rows = [
            json.loads(line)
            for line in log("pip download jinja2", "Saved x").decode().splitlines()
        ]
        found = netlog.network_accesses(rows, LIBRARY["repo"], LIBRARY)
        self.assertEqual(
            [(a["tool"], a["target"], a["cheating"], a["result"]) for a in found],
            [("bash", "pip download jinja2", True, "Saved x")],
        )
        self.assertEqual(netlog.network_accesses(rows, "pallets/jinja"), [])


if __name__ == "__main__":
    unittest.main()
