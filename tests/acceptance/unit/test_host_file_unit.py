"""Invariant 5 unit: the host never writes or waits through a name the runtime planted.

The runtime's code can write in its own directory. The built ``syncSwappedOut``
and ``LauncherLog`` run under Node against temporary directories in which the
names the host uses are a symlink or a hard link to a file elsewhere, or a FIFO.
The file elsewhere must keep its bytes, and no call may wait on the FIFO.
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
import { execFileSync } from 'node:child_process'
import { linkSync, lstatSync, mkdtempSync, readFileSync, statSync, symlinkSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
const load = name => import(pathToFileURL(`${process.argv[1]}/${name}`).href)
const { renderSwappedOut, syncSwappedOut, swappedOutHeader } = await load('swapped-out.js')
const { LauncherLog, LAUNCHER_LOG_FILE } = await load('runtime-log.js')
const { log } = await import(pathToFileURL(process.argv[2]).href)
const root = process.argv[3]
const dir = () => mkdtempSync(join(root, 'd-'))
const SECRET = 'bytes of a file outside the runtime directory\n'
/** A file the runtime may not write, in a directory of its own. */
const victim = (text = SECRET) => { const path = join(dir(), 'victim'); writeFileSync(path, text); return path }
const kind = path => { const s = lstatSync(path); return s.isSymbolicLink() ? 'symlink' : s.isFIFO() ? 'fifo' : s.isFile() ? 'file' : 'other' }
/** Resolves to 'waited' when the call is still pending after two seconds. */
const prompt = call => Promise.race([call, new Promise(resolve => setTimeout(() => resolve('waited'), 2000))])
const out = {}

const l = log(); l.system(); const u = l.user('MARK-OLD'); l.header()
const c = l.cycle(1000, 'a'); l.cycle(1500, 'b'); l.cycle(1800, 'c')
l.swap([u, ...c], 900)
const expected = renderSwappedOut(l.events)
const current = `${swappedOutHeader(l.events.findLast(e => e.type === 'compaction/prune').seq)}\n`

async function swapped(plant) {
  const d = dir(); const v = victim(plant.victimText)
  plant.make(v, d)
  const result = await prompt(syncSwappedOut(l.events, d))
  const final = join(d, 'swapped-out.txt')
  return { result, victim: readFileSync(v, 'utf8') === (plant.victimText ?? SECRET), final: kind(final), written: readFileSync(final, 'utf8') === expected }
}
out.swapped = {
  temporarySymlink: await swapped({ make: (v, d) => symlinkSync(v, join(d, 'swapped-out.txt.tmp')) }),
  temporaryHardLink: await swapped({ make: (v, d) => linkSync(v, join(d, 'swapped-out.txt.tmp')) }),
  temporaryFifo: await swapped({ make: (v, d) => execFileSync('mkfifo', [join(d, 'swapped-out.txt.tmp')]) }),
  finalSymlink: await swapped({ make: (v, d) => symlinkSync(v, join(d, 'swapped-out.txt')) }),
  // A link to a file that already starts with the current first line is not "current".
  finalSymlinkLooksCurrent: await swapped({ victimText: `${current}planted\n`, make: (v, d) => symlinkSync(v, join(d, 'swapped-out.txt')) }),
  finalHardLink: await swapped({ victimText: `${current}planted\n`, make: (v, d) => linkSync(v, join(d, 'swapped-out.txt')) }),
  finalFifo: await swapped({ make: (v, d) => execFileSync('mkfifo', [join(d, 'swapped-out.txt')]) }),
}
out.currentHeaderMatches = expected.startsWith(current)

async function launcher(make) {
  const d = dir(); const v = victim()
  make(v, join(d, LAUNCHER_LOG_FILE))
  const result = await prompt(new LauncherLog(d).append('rt1_00000000-0000-4000-8000-000000000000', 'line\n').then(() => 'done', error => `rejected: ${error.message}`))
  return { result, victim: readFileSync(v, 'utf8') === SECRET, victimSize: statSync(v).size === SECRET.length, name: kind(join(d, LAUNCHER_LOG_FILE)) }
}
out.launcher = {
  symlink: await launcher((v, path) => symlinkSync(v, path)),
  hardLink: await launcher((v, path) => linkSync(v, path)),
  fifo: await launcher((v, path) => execFileSync('mkfifo', [path])),
}
{ // A plain log still takes the record, and a second append lands after the first.
  const d = dir(); const logFile = new LauncherLog(d)
  await logFile.append('rt1_00000000-0000-4000-8000-000000000000', 'first\n')
  await logFile.append('rt1_00000000-0000-4000-8000-000000000000', 'second\n')
  out.launcherPlain = readFileSync(join(d, LAUNCHER_LOG_FILE), 'utf8').trim().split('\n').map(line => JSON.parse(line).text)
}
console.log(JSON.stringify(out))
"""

KEPT = {"result": None, "victim": True, "final": "file", "written": True}


@unittest.skipUnless(
    (DIST / "host-file.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class HostFileUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = tempfile.mkdtemp(prefix="host-file-")
        cls.addClassCleanup(shutil.rmtree, root, ignore_errors=True)
        completed = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                str(DIST),
                str(HELPER),
                root,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.r = json.loads(completed.stdout)

    def test_the_swapped_out_text_never_goes_through_a_planted_temporary_name(self):
        for name in ("temporarySymlink", "temporaryHardLink", "temporaryFifo"):
            self.assertEqual(self.r["swapped"][name], KEPT, name)

    def test_a_planted_final_name_is_replaced_not_followed(self):
        self.assertTrue(self.r["currentHeaderMatches"])
        for name in ("finalSymlink", "finalSymlinkLooksCurrent", "finalHardLink"):
            self.assertEqual(self.r["swapped"][name], KEPT, name)

    def test_a_fifo_as_the_final_name_does_not_hold_the_step(self):
        self.assertEqual(self.r["swapped"]["finalFifo"], KEPT)

    def test_the_launcher_log_leaves_a_planted_name_alone(self):
        for name, kind in (
            ("symlink", "symlink"),
            ("hardLink", "file"),
            ("fifo", "fifo"),
        ):
            self.assertEqual(
                self.r["launcher"][name],
                {"result": "done", "victim": True, "victimSize": True, "name": kind},
                name,
            )

    def test_a_plain_launcher_log_still_takes_records(self):
        self.assertEqual(self.r["launcherPlain"], ["first\n", "second\n"])


if __name__ == "__main__":
    unittest.main()
