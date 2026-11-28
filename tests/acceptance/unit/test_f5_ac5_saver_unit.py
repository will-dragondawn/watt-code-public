"""F5 AC-5 unit: swap-setting edits are saved one at a time on top of the confirmed settings.

Two quick edits to different fields must both survive, whatever the timing of
the replies; an edit that the confirmed settings make invalid is refused
without a request; a failed request leaves the confirmed settings as they were.
"""

import json
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
SAVER = ROOT / "packages" / "dsh-plugin" / "dist" / "client" / "swap-settings-saver.js"

SCRIPT = r"""
import { pathToFileURL } from 'node:url'
const { createSwapSaver } = await import(pathToFileURL(process.argv[1]).href)
const initial = { v: 2, highPercent: 60, lowPercent: 20, keepCycles: 10 }
const out = {}
{ // The first reply is held back until the second edit has been made.
  const sent = []; let release
  const gate = new Promise(resolve => { release = resolve })
  const saver = createSwapSaver(initial, async (settings) => { sent.push(settings); if (sent.length === 1) await gate; return { ok: true, settings } })
  const first = saver.save('highPercent', 70)
  const second = saver.save('lowPercent', 25)
  await new Promise(resolve => setTimeout(resolve, 20))
  const sentWhileWaiting = sent.length
  release()
  out.delayed = { sentWhileWaiting, outcomes: [await first, await second], sent, final: saver.current() }
}
{ // Replies in submission order, no delay.
  const sent = []
  const saver = createSwapSaver(initial, async (settings) => { sent.push(settings); return { ok: true, settings } })
  await Promise.all([saver.save('highPercent', 70), saver.save('lowPercent', 25), saver.save('keepCycles', 3)])
  out.inOrder = { sent, final: saver.current() }
}
{ // Validity is judged against what is confirmed when the save runs.
  const sent = []
  const saver = createSwapSaver(initial, async (settings) => { sent.push(settings); return { ok: true, settings } })
  const raise = saver.save('highPercent', 90)
  const low = saver.save('lowPercent', 70)        // valid only because high became 90
  const bad = saver.save('lowPercent', 95)        // not below 90
  const same = saver.save('keepCycles', 10)
  out.validity = { outcomes: [(await raise).kind, (await low).kind, (await bad).kind, (await same).kind], requests: sent.length, final: saver.current() }
}
{ // A refused or failed request changes nothing; later saves still run.
  let mode = 'invalid'
  const saver = createSwapSaver(initial, async (settings) => {
    if (mode === 'invalid') return { ok: false, invalid: true, message: 'bad' }
    if (mode === 'throw') throw new Error('offline')
    return { ok: true, settings }
  })
  const refused = await saver.save('highPercent', 70)
  mode = 'throw'
  const failed = await saver.save('highPercent', 70)
  mode = 'ok'
  const saved = await saver.save('highPercent', 70)
  out.failures = { refused: refused.kind, failed: [failed.kind, failed.message], afterFailures: failed.settings, saved: saved.kind, final: saver.current() }
}
console.log(JSON.stringify(out))
"""


@unittest.skipUnless(
    SAVER.is_file(), "plugin artifacts are missing; run scripts/build.py"
)
class F5Ac5SaverUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            ["node", "--input-type=module", "-e", SCRIPT, str(SAVER)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.r = json.loads(completed.stdout)

    def test_two_quick_edits_both_survive_a_slow_first_reply(self):
        d = self.r["delayed"]
        # The second request waits for the first and is built on its result.
        self.assertEqual(d["sentWhileWaiting"], 1)
        self.assertEqual(
            d["sent"],
            [
                {"v": 2, "highPercent": 70, "lowPercent": 20, "keepCycles": 10},
                {"v": 2, "highPercent": 70, "lowPercent": 25, "keepCycles": 10},
            ],
        )
        self.assertEqual(
            d["final"], {"v": 2, "highPercent": 70, "lowPercent": 25, "keepCycles": 10}
        )
        self.assertEqual([o["kind"] for o in d["outcomes"]], ["saved", "saved"])

    def test_edits_in_order_accumulate(self):
        self.assertEqual(
            self.r["inOrder"]["final"],
            {"v": 2, "highPercent": 70, "lowPercent": 25, "keepCycles": 3},
        )
        self.assertEqual(len(self.r["inOrder"]["sent"]), 3)

    def test_validity_follows_the_confirmed_settings(self):
        v = self.r["validity"]
        self.assertEqual(v["outcomes"], ["saved", "saved", "invalid", "unchanged"])
        self.assertEqual(v["requests"], 2)
        self.assertEqual(
            v["final"], {"v": 2, "highPercent": 90, "lowPercent": 70, "keepCycles": 10}
        )

    def test_a_refused_or_failed_request_changes_nothing(self):
        f = self.r["failures"]
        self.assertEqual(f["refused"], "invalid")
        self.assertEqual(f["failed"][0], "failed")
        self.assertIn("offline", f["failed"][1])
        self.assertEqual(f["afterFailures"]["highPercent"], 60)
        self.assertEqual((f["saved"], f["final"]["highPercent"]), ("saved", 70))


if __name__ == "__main__":
    unittest.main()
