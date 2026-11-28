"""image-context AC-4 unit (R12): control protocol v6; an output item is {"text"} or {"image": absolute path}."""

import json
import re
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
PROTOCOL = ROOT / "packages" / "dsh-plugin" / "dist" / "runtime-protocol.js"
SERVER = ROOT / "packages" / "runtime" / "watt_code_runtime" / "server.py"
RUNTIME = "rt1_12345678-1234-4123-8123-123456789abc"

SCRIPT = r"""
const [path, runtimeId] = process.argv.slice(1)
const p = await import(path)
const attempt = fn => { try { return { ok: fn() } } catch (error) { return { error: error.message } } }
const result = outputs => ({ outputs, outcome: { kind: 'ok' } })
console.log(JSON.stringify({
  version: p.RUNTIME_PROTOCOL_VERSION,
  mixed: attempt(() => p.parseCellResult(result([{ text: 'a' }, { image: '/abs/one.png' }, { text: 'b' }]))),
  relative: attempt(() => p.parseOutputItem({ image: 'one.png' })),
  dotRelative: attempt(() => p.parseOutputItem({ image: './one.png' })),
  emptyImage: attempt(() => p.parseOutputItem({ image: '' })),
  bothKeys: attempt(() => p.parseOutputItem({ text: 'a', image: '/abs/one.png' })),
  imageExtra: attempt(() => p.parseOutputItem({ image: '/abs/one.png', name: 'one.png' })),
  imageNotString: attempt(() => p.parseOutputItem({ image: 7 })),
  noKeys: attempt(() => p.parseOutputItem({})),
  otherKey: attempt(() => p.parseOutputItem({ video: '/abs/a.mp4' })),
  inResult: attempt(() => p.parseCellResult(result([{ image: 'one.png' }]))),
  v5Response: attempt(() => p.parseResponseFrame({ v: 5, requestId: 'r', runtimeId, type: 'ok' }, 'r', runtimeId)),
  v5Event: attempt(() => p.parseEventFrame({ v: 5, requestId: null, runtimeId, type: 'service_stale', service: 'x' }, runtimeId)),
  v7Response: attempt(() => p.parseResponseFrame({ v: 7, requestId: 'r', runtimeId, type: 'ok' }, 'r', runtimeId)),
}))
"""


@unittest.skipUnless(
    PROTOCOL.is_file(), "plugin artifacts are missing; run scripts/build.py"
)
class ImageContextAc4ProtocolUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            ["node", "--input-type=module", "-e", SCRIPT, str(PROTOCOL), RUNTIME],
            capture_output=True,
            text=True,
            check=True,
        )
        cls.r = json.loads(completed.stdout)

    def test_both_sides_speak_v7(self):
        self.assertEqual(self.r["version"], 7)
        server = SERVER.read_text(encoding="utf-8")
        self.assertEqual(re.search(r"^PROTOCOL_VERSION = (\d+)$", server, re.M).group(1), "7")  # fmt: skip
        self.assertIn("ok", self.r["v7Response"])

    def test_v5_frames_are_refused(self):
        for name in ("v5Response", "v5Event"):
            self.assertIn("unsupported version", self.r[name]["error"], name)

    def test_text_and_image_items_are_read_in_order(self):
        self.assertEqual(
            self.r["mixed"]["ok"]["outputs"],
            [{"text": "a"}, {"image": "/abs/one.png"}, {"text": "b"}],
        )

    def test_any_other_item_shape_is_refused(self):
        for name in (
            "relative",
            "dotRelative",
            "emptyImage",
            "bothKeys",
            "imageExtra",
            "imageNotString",
            "noKeys",
            "otherKey",
            "inResult",
        ):
            self.assertIn("error", self.r[name], name)


if __name__ == "__main__":
    unittest.main()
