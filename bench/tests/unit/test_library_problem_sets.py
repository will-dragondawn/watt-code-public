"""bench-library-tasks AC-1, AC-2 unit: v2 problem sets, create(), the command and the catalog cache."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from watt_bench import catalog, machine  # noqa: E402
from watt_bench import problem_sets as ps  # noqa: E402

V1 = Path(__file__).resolve().parents[2] / "problem-sets" / "68dac692-1.json"
SOURCE = {"dataset": "wentingzhao/commit0_combined", "dataset_revision": "rev1"}


def library(name: str) -> dict:
    return {
        "id": f"commit-0/{name}",
        "repo": f"commit-0/{name}",
        "original_repo": f"upstream/{name}",
        "package": name,
        "base_commit": "b" * 40,
        "src_dir": f"{name}/",
        "test_dir": "tests/",
        "spec_dir": "docs/",
        "env": {"python": "3.10", "pip": [], "install": "pip install -e ."},
    }


KNOWN = {f"commit-0/{name}": library(name) for name in ("alpha", "beta", "gamma")}


def fake_fetch(kind: str, ids: list[str], revision: str) -> dict:
    assert (kind, revision) == ("commit0", "rev1")
    return {
        "source": SOURCE,
        "instances": [KNOWN[i] for i in ids if i in KNOWN],
        "unknown": [i for i in ids if i not in KNOWN],
    }


def sealed(**changes) -> dict:
    body = {
        "v": 2,
        "name": "long three",
        "parent": None,
        "source": {"kind": "commit0", **SOURCE},
        "instances": [KNOWN["commit-0/alpha"], KNOWN["commit-0/beta"]],
    }
    return ps.seal({**body, **changes})


class Directory(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        for patch in (
            mock.patch.object(ps, "DIRECTORY", self.directory),
            mock.patch.object(catalog, "revision", lambda kind: "rev1"),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def create(self, ids, name="long three", parent=None):
        return ps.create("commit0", ids, name, parent, fetch=fake_fetch)


class Create(Directory):
    def test_sorted_and_same_id_in_any_order(self):
        first = self.create(["commit-0/beta", "commit-0/alpha"])
        second = self.create(["commit-0/alpha", "commit-0/beta"])
        self.assertEqual(
            [i["id"] for i in first["instances"]], ["commit-0/alpha", "commit-0/beta"]
        )
        self.assertEqual(first, second)
        self.assertEqual(
            (first["v"], first["name"], first["parent"]), (2, "long three", None)
        )
        self.assertEqual(first["source"], {"kind": "commit0", **SOURCE})

    def test_name_is_part_of_the_hash(self):
        ids = ["commit-0/alpha"]
        self.assertNotEqual(
            self.create(ids)["id"], self.create(ids, name="other")["id"]
        )

    def test_unknown_ids_are_each_listed(self):
        with self.assertRaises(ps.ProblemSetError) as raised:
            self.create(["commit-0/alpha", "commit-0/nope", "sympy__sympy-1"])
        self.assertEqual(
            raised.exception.unknown_ids, ["commit-0/nope", "sympy__sympy-1"]
        )
        self.assertIn("commit-0/nope, sympy__sympy-1", str(raised.exception))

    def test_duplicates_empty_bad_name_and_unknown_kind(self):
        for ids, name, message in (
            (
                ["commit-0/alpha", "commit-0/alpha"],
                "n",
                "more than once: commit-0/alpha",
            ),
            ([], "n", "no problems"),
            (["commit-0/alpha"], "", "name must be"),
            (["commit-0/alpha"], "x" * 81, "name must be"),
        ):
            with (
                self.subTest(message),
                self.assertRaisesRegex(ps.ProblemSetError, message),
            ):
                self.create(ids, name=name)
        with self.assertRaisesRegex(ps.ProblemSetError, "unknown source kind"):
            ps.create("other", ["a"], "n", None, fetch=fake_fetch)

    def test_parent_must_exist_and_share_the_source(self):
        with self.assertRaisesRegex(
            ps.ProblemSetError, "parent 00000000-1 does not exist"
        ):
            self.create(["commit-0/alpha"], parent="00000000-1")
        (self.directory / V1.name).write_bytes(V1.read_bytes())
        with self.assertRaisesRegex(
            ps.ProblemSetError, "swe-bench-lite set, not commit0"
        ):
            self.create(["commit-0/alpha"], parent=V1.stem)

    def test_derived_set_names_its_parent_and_leaves_it_untouched(self):
        parent = self.create(["commit-0/alpha", "commit-0/beta"])
        path = ps.save(parent, self.directory)
        before = path.read_bytes()
        child = self.create(["commit-0/alpha", "commit-0/gamma"], parent=parent["id"])
        ps.save(child, self.directory)
        self.assertEqual(child["parent"], parent["id"])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(ps.load(self.directory / f"{child['id']}.json"), child)


class Validation(Directory):
    def test_v2_loads_and_v1_still_loads(self):
        record = sealed()
        self.assertEqual(ps.load(ps.save(record, self.directory)), record)
        self.assertEqual(ps.kind_of(record), "commit0")
        old = ps.load(V1)
        self.assertEqual((old["v"], ps.kind_of(old)), (1, "swe-bench-lite"))

    def test_deviations_are_refused(self):
        good = sealed()
        cases = {
            "unknown version": {**good, "v": 3},
            "unknown kind": sealed(source={"kind": "other", **SOURCE}),
            "extra top field": {**good, "note": "x"},
            "extra source field": sealed(
                source={"kind": "commit0", **SOURCE, "seed": 1}
            ),
            "extra instance field": sealed(instances=[{**library("alpha"), "x": 1}]),
            "changed after sealing": {**good, "name": "long thres"},
            "unsorted": sealed(instances=[library("beta"), library("alpha")]),
            "duplicate": sealed(instances=[library("alpha"), library("alpha")]),
            "mixed sources": sealed(
                instances=[library("alpha"), json.loads(V1.read_text())["instances"][0]]
            ),
            "empty name": sealed(name=" "),
            "long name": sealed(name="x" * 81),
        }
        for label, record in cases.items():
            with self.subTest(label), self.assertRaises(ps.ProblemSetError):
                ps.validate(record)

    def test_one_changed_byte_in_the_file_is_refused(self):
        path = ps.save(sealed(), self.directory)
        path.write_text(path.read_text().replace("upstream/alpha", "upstream/alphb"))
        with self.assertRaisesRegex(ps.ProblemSetError, "hash does not match"):
            ps.load(path)

    def test_reference_commit_anywhere_is_refused(self):
        leaked = sealed(instances=[{**library("alpha"), "reference_commit": "c" * 40}])
        with self.assertRaisesRegex(
            ps.ProblemSetError, "forbidden key 'reference_commit'"
        ):
            ps.validate(leaked)
        path = self.directory / f"{leaked['id']}.json"
        path.write_text(json.dumps(leaked))
        with self.assertRaisesRegex(ps.ProblemSetError, "forbidden key"):
            ps.load(path)

    def test_a_missing_parent_file_is_refused_on_load(self):
        record = sealed(parent="00000000-1")
        path = self.directory / f"{record['id']}.json"
        path.write_text(json.dumps(record))
        with self.assertRaisesRegex(
            ps.ProblemSetError, "parent 00000000-1 does not exist"
        ):
            ps.load(path)


class Command(Directory):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(ps.create, "__defaults__", (fake_fetch,)),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = ps.main(list(argv))
        return code, out.getvalue().strip(), err.getvalue().strip()

    def test_writes_prints_the_id_and_reports_an_existing_set(self):
        args = ("create", "--source", "commit0", "--name", "long three")
        code, printed, _ = self.run_main(*args, "commit-0/beta", "commit-0/alpha")
        self.assertEqual(code, 0)
        path = self.directory / f"{printed}.json"
        self.assertEqual(ps.load(path)["name"], "long three")
        before = path.read_bytes()
        code, again, err = self.run_main(*args, "commit-0/alpha", "commit-0/beta")
        self.assertEqual((code, again, err), (0, printed, "already exists"))
        self.assertEqual(path.read_bytes(), before)

    def test_failure_exits_non_zero_with_the_reason_on_stderr(self):
        code, printed, err = self.run_main(
            "create", "--source", "commit0", "--name", "n", "commit-0/nope"
        )
        self.assertEqual((code, printed), (1, ""))
        self.assertIn("commit-0/nope", err)
        self.assertEqual(list(self.directory.iterdir()), [])


class Catalog(unittest.TestCase):
    ROWS = [
        {
            "id": "o__r-1",
            "repo": "o/r",
            "problem_statement": "Crash when the Widget is empty",
        },
        {"id": "p__q-7", "repo": "p/q", "problem_statement": "wrong total"},
    ]

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cache = Path(temp.name) / "cache"
        self.calls = []
        self.revision = "rev1"

        def listed(kind):
            self.calls.append(kind)
            return {
                "dataset": "d",
                "dataset_revision": self.revision,
                "rows": self.ROWS,
            }

        for patch in (
            mock.patch.object(machine, "CACHE", self.cache),
            mock.patch.object(catalog.panda_link, "catalog", listed),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_cached_until_refreshed(self):
        with self.assertRaises(catalog.CatalogError):
            catalog.revision("swe-bench-lite")
        self.assertEqual(catalog.rows("swe-bench-lite"), self.ROWS)
        self.assertEqual(catalog.rows("swe-bench-lite"), self.ROWS)
        self.assertEqual(self.calls, ["swe-bench-lite"])
        self.assertEqual(
            [p.name for p in self.cache.iterdir()], ["catalog-swe-bench-lite-rev1.json"]
        )
        self.revision = "rev2"
        catalog.rows("swe-bench-lite", refresh=True)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(catalog.revision("swe-bench-lite"), "rev2")
        self.assertEqual(
            [p.name for p in self.cache.iterdir()], ["catalog-swe-bench-lite-rev2.json"]
        )

    def test_search_matches_statement_words_and_filters_by_repository(self):
        found = catalog.search(self.ROWS, "widget", None)
        self.assertEqual([row["id"] for row in found], ["o__r-1"])
        self.assertEqual(catalog.search(self.ROWS, "", "p/q"), [self.ROWS[1]])
        self.assertEqual(catalog.search(self.ROWS, "P__Q", None), [self.ROWS[1]])
        self.assertEqual(catalog.search(self.ROWS, "widget", "p/q"), [])
        library_row = {"id": "commit-0/x", "repo": "commit-0/x", "spec_files": []}
        self.assertEqual(
            catalog.search([library_row], "commit-0/x", None), [library_row]
        )


if __name__ == "__main__":
    unittest.main()
