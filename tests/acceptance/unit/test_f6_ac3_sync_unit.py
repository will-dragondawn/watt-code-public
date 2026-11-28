"""F6 AC-3 unit: the swapped-out file is rewritten exactly when its first line is stale.

The built ``syncSwappedOut`` runs under Node against temporary directories:
missing file, stale first line, current first line with an edited body, a log
without a swap, a target that cannot be written, and no rendering when the
first line is already current.
"""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
HELPER = Path(__file__).resolve().parent / "helpers" / "f5_log.mjs"

SCRIPT = r"""
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
const { renderSwappedOut, syncSwappedOut, swappedOutHeader } = await import(pathToFileURL(process.argv[1]).href)
const { log } = await import(pathToFileURL(process.argv[2]).href)
const root = process.argv[3]
const dir = () => mkdtempSync(join(root, 'd-'))
const out = {}

function swappedLog() {
  const l = log(); l.system(); const u = l.user('MARK-OLD'); l.header()
  const c = l.cycle(1000, 'a'); l.cycle(1500, 'b'); l.cycle(1800, 'c')
  l.swap([u, ...c], 900)
  return l
}
const l = swappedLog()
const expected = renderSwappedOut(l.events)

{ // No file: written, equal to the rendering, no temporary file left.
  const d = dir()
  const result = await syncSwappedOut(l.events, d)
  out.missing = { result, same: readFileSync(join(d, 'swapped-out.txt'), 'utf8') === expected, names: readdirSync(d) }
}
{ // A different first line: rewritten.
  const d = dir()
  writeFileSync(join(d, 'swapped-out.txt'), `${swappedOutHeader(1)}\nold body\n`)
  const result = await syncSwappedOut(l.events, d)
  out.stale = { result, same: readFileSync(join(d, 'swapped-out.txt'), 'utf8') === expected }
}
{ // An empty file and a file without a newline are stale too.
  const d = dir()
  writeFileSync(join(d, 'swapped-out.txt'), '')
  await syncSwappedOut(l.events, d)
  const empty = readFileSync(join(d, 'swapped-out.txt'), 'utf8') === expected
  writeFileSync(join(d, 'swapped-out.txt'), expected.split('\n')[0].slice(0, -1))
  await syncSwappedOut(l.events, d)
  out.partial = { empty, cut: readFileSync(join(d, 'swapped-out.txt'), 'utf8') === expected }
}
{ // The current first line with an edited body: bytes untouched.
  const d = dir()
  const edited = `${expected.split('\n')[0]}\nedited by the model\n`
  writeFileSync(join(d, 'swapped-out.txt'), edited)
  const result = await syncSwappedOut(l.events, d)
  out.edited = { result, same: readFileSync(join(d, 'swapped-out.txt'), 'utf8') === edited }
}
{ // A log without a swap: nothing is created.
  const d = dir()
  const plain = log(); plain.system(); plain.user('task'); plain.header(); plain.cycle(1000, 'a')
  out.noSwap = { result: await syncSwappedOut(plain.events, d), names: readdirSync(d) }
}
{ // The target path is a directory: one line, no throw; fixed once the directory is gone.
  const d = dir()
  mkdirSync(join(d, 'swapped-out.txt'))
  out.blocked = { result: await syncSwappedOut(l.events, d) }
  out.noDir = { result: await syncSwappedOut(l.events, join(d, 'absent')) }
}
{ // A swapped event whose body throws when read stands in for a rendering that
  // throws: with a current first line it is never read, with a stale one the
  // failure comes back as the one-line reason.
  const p = swappedLog()
  const poisoned = p.events.map(event => event.type !== 'tool/result' ? event : {
    ...event,
    data: Object.defineProperty({ turn: 1, step: 1 }, 'message', { enumerable: true, get() { throw new Error('rendered') } }),
  })
  const d = dir()
  const current = `${expected.split('\n')[0]}\nbody\n`
  writeFileSync(join(d, 'swapped-out.txt'), current)
  const skipped = await syncSwappedOut(poisoned, d)
  const stale = dir()
  out.noRender = { skipped, same: readFileSync(join(d, 'swapped-out.txt'), 'utf8') === current, rendered: await syncSwappedOut(poisoned, stale), names: readdirSync(stale) }
}
console.log(JSON.stringify(out))
"""


@unittest.skipUnless(
    (DIST / "swapped-out.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class F6Ac3SyncUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = tempfile.mkdtemp(prefix="f6-ac3-")
        cls.addClassCleanup(shutil.rmtree, root, ignore_errors=True)
        completed = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                str(DIST / "swapped-out.js"),
                str(HELPER),
                root,
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.r = json.loads(completed.stdout)

    def test_a_missing_file_is_written_whole(self):
        self.assertEqual(
            self.r["missing"],
            {"result": None, "same": True, "names": ["swapped-out.txt"]},
        )

    def test_a_stale_first_line_is_rewritten(self):
        self.assertEqual(self.r["stale"], {"result": None, "same": True})
        self.assertEqual(self.r["partial"], {"empty": True, "cut": True})

    def test_a_current_first_line_with_an_edited_body_is_left_alone(self):
        self.assertEqual(self.r["edited"], {"result": None, "same": True})

    def test_a_log_without_a_swap_creates_nothing(self):
        self.assertEqual(self.r["noSwap"], {"result": None, "names": []})

    def test_a_failure_is_one_line_and_never_thrown(self):
        for case in ("blocked", "noDir"):
            reason = self.r[case]["result"]
            self.assertTrue(reason.startswith("swapped-out.txt: "), reason)
            self.assertNotIn("\n", reason)

    def test_a_current_file_is_not_rendered_again(self):
        case = self.r["noRender"]
        self.assertIsNone(case["skipped"])
        self.assertTrue(case["same"])
        # The same log does throw when it has to be rendered.
        self.assertEqual(case["rendered"], "swapped-out.txt: rendered")
        self.assertEqual(case["names"], [])
