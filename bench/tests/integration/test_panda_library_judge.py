"""bench-library-tasks AC-3 on panda: partial scores line up, limits count what ran, and only counts come back."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SERIAL_REASON = (
    "every panda call replaces the same bench-code directory on the judge host"
)
REQUIRES = "panda"

BENCH = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BENCH))
from watt_bench import attempt, catalog, panda_link, workdir  # noqa: E402

LIBRARY = "commit-0/jinja"
COUNT_KEYS = {"passed", "reference_passed", "failed", "errors", "truncated", "seconds"}


def images() -> list[str]:
    return subprocess.run(
        ["ssh", "-o", "BatchMode=yes", panda_link.HOST,
         "docker images --format '{{.Repository}}:{{.Tag}}'"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()  # fmt: skip


@unittest.skipUnless(panda_link.reachable(), "the judge host is not reachable")
class PandaLibraryJudge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        catalog.rows("commit0")
        cls.fetched = panda_link.fetch(
            "commit0", [LIBRARY], catalog.revision("commit0")
        )
        cls.problem_set = {"source": cls.fetched["source"]}

    @classmethod
    def tearDownClass(cls):
        # Whichever test ran last, the library's image does not stay on the judge host.
        panda_link.remove_library_image(LIBRARY)

    def test_scores_line_up_and_limits_count_what_ran(self):
        with panda_link._judge_host_lock():
            panda_link.push_code()
            done = panda_link.run_module(
                "watt_bench.panda.library_judge_check",
                [
                    "--library", LIBRARY,
                    "--dataset", self.fetched["source"]["dataset"],
                    "--revision", self.fetched["source"]["dataset_revision"],
                    "--state", panda_link.LIBRARY_STATE,
                    "--work", f"~/{panda_link.ROOT}/work/library-judge-check",
                    "--empty-half-of", "src/jinja2/tests.py",
                    "--loop-one", "src/jinja2/filters.py:do_upper",
                    "--loop-all", "src/jinja2/environment.py:Template.render",
                ],
            )  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        got = json.loads(done.stdout.strip().splitlines()[-1])
        for name, counts in got.items():
            self.assertEqual(
                set(counts), COUNT_KEYS, name
            )  # counts only: no test names
        total = got["reference"]["reference_passed"]
        self.assertGreater(total, 100)
        self.assertEqual(got["reference"]["passed"], total)
        self.assertLess(got["start"]["passed"], total * 0.1)
        self.assertLess(got["start"]["passed"], got["half"]["passed"])
        self.assertLess(got["half"]["passed"], total)
        # One endless function: its tests time out one by one, the rest still count.
        self.assertFalse(got["loop_one"]["truncated"])
        self.assertGreater(got["loop_one"]["failed"], 0)
        self.assertGreater(got["loop_one"]["passed"], total * 0.5)
        self.assertLess(got["loop_one"]["passed"], total)
        # Nearly everything endless: the overall limit cuts the run; what ran is counted, not an error.
        self.assertTrue(got["loop_all"]["truncated"])
        ran = sum(got["loop_all"][key] for key in ("passed", "failed", "errors"))
        self.assertGreater(ran, 0)
        self.assertLess(ran, total)

    def test_a_src_dir_from_this_machine_is_judged_and_the_image_then_removed(self):
        with tempfile.TemporaryDirectory() as temp:
            work = workdir.prepare_library(
                self.fetched["instances"][0], Path(temp) / "w"
            )
            self.assertIsNone(work.failed)
            archive = Path(temp) / "src.tar.gz"
            archive.write_bytes(
                attempt.collect_src(work.repo, self.fetched["instances"][0]["src_dir"])
            )
            counts = panda_link.library_judge(
                self.problem_set, LIBRARY, archive, "test-library-judge", "probe"
            )
        self.assertEqual(set(counts), COUNT_KEYS)
        self.assertGreater(counts["reference_passed"], 100)
        self.assertLess(counts["passed"], counts["reference_passed"] * 0.1)
        self.assertIn("watt-bench.library.jinja:latest", images())
        panda_link.remove_library_image(LIBRARY)
        self.assertNotIn("watt-bench.library.jinja:latest", images())


if __name__ == "__main__":
    unittest.main()
