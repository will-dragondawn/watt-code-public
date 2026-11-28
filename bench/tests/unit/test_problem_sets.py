"""F4 AC-1 unit: the quota rule, the canonical hash and strict loading."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from watt_bench import problem_sets as ps  # noqa: E402
from watt_bench.panda import make_problem_set as mk  # noqa: E402


def instance(i: str, repo: str = "o/r") -> dict:
    return {
        "id": i,
        "repo": repo,
        "base_commit": "a" * 40,
        "problem_statement": f"fix {i}",
        "difficulty": "small",
        "difficulty_source": "patch_lines",
        "env": {
            "python": "3.9.20",
            "pip": ["pytest==7.4.4"],
            "install": "python -m pip install -e .",
        },
    }


def sealed(instances=None) -> dict:
    return ps.seal(
        {
            "v": 1,
            "source": {
                "dataset": "SWE-bench/SWE-bench_Lite",
                "dataset_revision": "r1",
                "verified_revision": "r2",
                "tasks_commit": "c",
                "repos": ["o/r"],
                "size": 2,
                "seed": 42,
                "patch_line_bins": [6, 20],
            },
            "instances": instances or [instance("o__r-1"), instance("o__r-2")],
        }
    )


class LargestRemainder(unittest.TestCase):
    def test_leftovers_go_by_largest_remainder_then_key(self):
        self.assertEqual(
            ps.largest_remainder({"a": 5, "b": 3, "c": 2}, 4), {"a": 2, "b": 1, "c": 1}
        )
        self.assertEqual(ps.largest_remainder({"b": 1, "a": 1}, 1), {"a": 1, "b": 0})

    def test_every_repo_gets_one_then_size_decides(self):
        self.assertEqual(
            ps.repo_quotas({"big": 100, "mid": 30, "tiny": 1}, 6),
            {"big": 3, "mid": 2, "tiny": 1},
        )
        with self.assertRaises(ValueError):
            ps.repo_quotas({"a": 5, "b": 5, "c": 5}, 2)

    def test_allocation_cells_and_seed(self):
        pool = {
            "big": {
                "small": [f"b-s{i}" for i in range(6)],
                "medium": [f"b-m{i}" for i in range(3)],
                "large": ["b-l0"],
            },
            "tiny": {"large": ["t-l0"]},
        }
        chosen = ps.allocate(pool, 5, seed=7)
        self.assertEqual(chosen, ps.allocate(pool, 5, seed=7))
        self.assertEqual(len(chosen), 5)
        self.assertIn("t-l0", chosen)
        big = [c for c in chosen if c.startswith("b-")]
        # big gets 4 of its 10: small 2.4, medium 1.2, large 0.4 -> 2, 1, 0; the leftover ties at 0.4 and goes to 'large' by key.
        self.assertEqual(len(big), 4)
        self.assertEqual(sum(c.startswith("b-s") for c in big), 2)
        self.assertEqual(sum(c.startswith("b-m") for c in big), 1)
        self.assertEqual(sum(c.startswith("b-l") for c in big), 1)
        self.assertNotEqual(ps.allocate(pool, 5, seed=7), ps.allocate(pool, 5, seed=8))


class Loading(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="ps-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def test_round_trip_and_id_from_hash(self):
        record = sealed()
        path = ps.save(record, self.dir)
        self.assertEqual(ps.load(path), record)
        self.assertEqual(record["id"], f"{record['sha256'][:8]}-2")
        with self.assertRaises(FileExistsError):
            ps.save(record, self.dir)

    def test_any_changed_byte_is_refused(self):
        path = ps.save(sealed(), self.dir)
        text = path.read_text()
        path.write_text(text.replace("fix o__r-1", "fix o__r-X"))
        with self.assertRaisesRegex(ps.ProblemSetError, "hash does not match"):
            ps.load(path)

    def test_unknown_version_extra_fields_and_answers_are_refused(self):
        for mutate, message in (
            (lambda r: r.update(v=3), "unknown problem-set version"),
            (lambda r: r.update(extra=1), "expected keys"),
            (lambda r: r["instances"][0].update(patch="diff"), "forbidden key 'patch'"),
            (
                lambda r: r["instances"][0]["env"].update(FAIL_TO_PASS=[]),
                "forbidden key",
            ),
        ):
            record = sealed()
            mutate(record)
            with self.assertRaisesRegex(ps.ProblemSetError, message):
                ps.validate(json.loads(json.dumps(record)))


class Recipe(unittest.TestCase):
    DOCKERFILE = """RUN <<EOF_1
cat <<'EOF_2' > /root/environment.yml
name: testbed
dependencies:
  - libffi=3.4.4=h6a678d5_1
  - pytest=7.4.4=py39h06a4308_0
  - python=3.9.20=he870216_1
  - six=1.16.0=pyhd3eb1b0_1
  - pip:
      - Werkzeug==2.0.3
prefix: /opt/miniconda3/envs/testbed

EOF_2
conda env create -f /root/environment.yml
EOF_1
RUN <<EOF_3
echo "Current environment: $CONDA_DEFAULT_ENV"
cd /testbed
apt-get update && apt-get install -y ffmpeg
sed -i 's/pytest/pytest -rA/' tox.ini
python -m pip install -e .

# Configure git
EOF_3
"""

    def test_python_pins_and_install_from_the_dockerfile(self):
        self.assertEqual(
            mk.parse_env(self.DOCKERFILE),
            {
                "python": "3.9.20",
                "pip": ["pytest==7.4.4", "six==1.16.0", "Werkzeug==2.0.3"],
                "install": "sed -i 's/pytest/pytest -rA/' tox.ini\npython -m pip install -e .",
            },
        )

    def test_difficulty_bands_by_changed_lines(self):
        patch = "--- a/x\n+++ b/x\n" + "+x\n" * 6
        self.assertEqual(mk.band_for(patch), "small")
        self.assertEqual(mk.band_for(patch + "-y\n"), "medium")
        self.assertEqual(mk.band_for("+z\n" * 21), "large")


if __name__ == "__main__":
    unittest.main()
