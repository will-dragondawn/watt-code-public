"""image-context AC-1/AC-4 unit (R3, R8, R9, R11): the block layout of a result with images, the counted not-shown lines, and the prompt entry."""

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
SKETCH = (ROOT / "tests" / "acceptance" / "sketches" / "image-context.md").read_text()
DOC = re.search(r'IMAGE_TO_LLM_DOC = """\\\n(.*?)"""', SKETCH, re.S).group(1)
UNSHOWN = "print(), help() and a bare expression do not reach you: use show_to_llm(value, size=<bytes>); for documentation, import inspect; show_to_llm(inspect.getdoc(obj), size=<bytes>)."
INTERRUPTED = "This execution was interrupted; existing variables are kept."
TRACEBACK = "Traceback (most recent call last):\nValueError: boom"

SCRIPT = r"""
const [finalizePath, indexPath, oldHome, T] = process.argv.slice(1)
const f = await import(finalizePath)
const preset = await import(indexPath)
const ref = n => ({ attachmentId: 'sha256:' + String(n).repeat(64), name: `img${n}.png` })
const render = (outputs, outcome, { limit = 2048, images, unshown = false } = {}) => {
  const exec = {}
  f.rememberResultLimit(exec, limit)
  if (images !== undefined) f.rememberImages(exec, images)
  return f.finalizeContent(exec, { value: { outputs, outcome, ...(unshown ? { unshown: true } : {}) } })
}
const error = { kind: 'model_error', traceback: T }
const four = [{ text: 'a' }, { image: '/w/one.png' }, { text: 'b' }, { image: '/w/two.jpg' }]
const both = [{ ref: ref(1) }, { ref: ref(2) }]
const long = [{ text: 'aaaaaaaaaa' }, { image: '/w/one.png' }, { text: 'b' }, { image: '/w/two.jpg' }]
const many = Array.from({ length: 40 }, (_, i) => ({ image: `/w/shots/number-${String(i).padStart(2, '0')}.png` }))
const tools = []
preset.apply({
  tools: { register(definition) { tools.push(definition) }, restrict() {} },
  systemPrompt: new Proxy({}, { get: () => () => () => {} }),
  wattCodeRuntime: {},
  on() {},
  effect() {},
}, { oldHome })
console.log(JSON.stringify({
  ok: render(four, { kind: 'ok' }, { images: both }),
  raised: render(four, error, { images: both }),
  cutInA: render(long, error, { images: both, limit: Buffer.byteLength(T) + 1 + 4 }),
  cutAtBoundary: render(long, error, { images: both, limit: Buffer.byteLength(T) + 1 + 10 }),
  cutInB: render([{ text: 'a' }, { image: '/w/one.png' }, { text: 'bbbbbbbbbb' }, { image: '/w/two.jpg' }, { text: 'c' }], { kind: 'ok' }, { images: both, limit: 6 }),
  imageFirst: render([{ image: '/w/one.png' }, { text: 'a' }], { kind: 'ok' }, { images: [{ ref: ref(1) }] }),
  imageOnly: render([{ image: '/w/one.png' }], { kind: 'ok' }, { images: [{ ref: ref(1) }] }),
  adjacent: render([{ text: 'a' }, { image: '/w/one.png' }, { image: '/w/two.jpg' }, { text: 'b' }], { kind: 'ok' }, { images: both }),
  interrupted: render([{ image: '/w/one.png' }, { text: 'a' }], { kind: 'interrupted' }, { images: [{ ref: ref(1) }] }),
  unshownAfterText: render([{ image: '/w/one.png' }, { text: 'a' }], { kind: 'ok' }, { images: [{ ref: ref(1) }], unshown: true }),
  unshownAfterImage: render([{ text: 'a' }, { image: '/w/one.png' }], { kind: 'ok' }, { images: [{ ref: ref(1) }], unshown: true }),
  oneNotShown: render(four, { kind: 'ok' }, { images: [{ reason: f.TYPE_REASON }, { ref: ref(2) }] }),
  noneShown: render(four, { kind: 'ok' }, { images: [{ reason: 'TOO_MANY_IMAGES' }, { reason: 'TOO_MANY_IMAGES' }] }),
  notSettled: render(four, { kind: 'ok' }),
  manyNotShown: render(many, { kind: 'ok' }, { images: many.map(() => ({ reason: f.MODEL_REASON })), limit: 2048 }),
  manyTotal: many.reduce((sum, item) => sum + Buffer.byteLength(f.imageNotShownText(item.image, f.MODEL_REASON)), 0) + many.length - 1,
  textOnly: render([{ text: 'a' }, { text: 'b' }], error, { limit: Buffer.byteLength(T) + 2 }),
  textOnlyUnshown: render([{ text: 'a' }], { kind: 'ok' }, { unshown: true }),
  reasons: [f.MODEL_REASON, f.UNKNOWN_REASON, f.TYPE_REASON, f.READ_REASON, f.STORE_REASON],
  prompt: preset.SYSTEM_PROMPT,
  tools: tools.map(tool => tool.name),
}))
"""


def text(value: str) -> dict:
    return {"type": "text", "text": value}


def image(n: int) -> dict:
    return {
        "type": "image",
        "attachment": {"attachmentId": "sha256:" + str(n) * 64, "name": f"img{n}.png"},
    }


def note(shown: int, total: int) -> str:
    return f"[truncated by execute_code: {shown} of {total} bytes]"


@unittest.skipUnless(
    (DIST / "index.js").is_file(), "plugin artifacts are missing; run scripts/build.py"
)
class ImageContextAc4LayoutUnit(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        old_home = tempfile.mkdtemp(prefix="image-context-oldhome-")
        cls.addClassCleanup(shutil.rmtree, old_home, ignore_errors=True)
        completed = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                (DIST / "finalize.js").as_uri(),
                (DIST / "index.js").as_uri(),
                old_home,
                TRACEBACK,
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        cls.r = json.loads(completed.stdout)

    def test_text_and_images_alternate_in_call_order(self):
        self.assertEqual(self.r["ok"], [text("a"), image(1), text("b"), image(2)])

    def test_the_first_sketch_example(self):
        self.assertEqual(
            self.r["raised"],
            [text(TRACEBACK + "\na"), image(1), text("b"), image(2)],
        )

    def test_the_second_sketch_example(self):
        total = len(TRACEBACK) + 1 + 10 + 1 + 1
        shown = len(TRACEBACK) + 1 + 4
        self.assertEqual(
            self.r["cutInA"],
            [text(TRACEBACK + "\naaaa\n" + note(shown, total)), image(1), image(2)],
        )

    def test_an_image_at_the_cut_comes_after_the_truncation_line(self):
        total = len(TRACEBACK) + 1 + 10 + 1 + 1
        shown = len(TRACEBACK) + 1 + 10
        self.assertEqual(
            self.r["cutAtBoundary"],
            [
                text(TRACEBACK + "\n" + "a" * 10 + "\n" + note(shown, total)),
                image(1),
                image(2),
            ],  # fmt: skip
        )

    def test_an_image_before_the_cut_keeps_its_place(self):
        # "a\nbbbbbbbbbb\nc" is 14 bytes; 6 are shown: "a", a newline, "bbbb".
        self.assertEqual(
            self.r["cutInB"],
            [text("a"), image(1), text("bbbb\n" + note(6, 14)), image(2)],
        )

    def test_images_at_the_edges_and_side_by_side(self):
        self.assertEqual(self.r["imageFirst"], [image(1), text("a")])
        self.assertEqual(self.r["imageOnly"], [image(1)])
        self.assertEqual(self.r["adjacent"], [text("a"), image(1), image(2), text("b")])

    def test_the_fixed_first_line_and_the_unshown_line(self):
        self.assertEqual(self.r["interrupted"], [text(INTERRUPTED), image(1), text("a")])  # fmt: skip
        self.assertEqual(self.r["unshownAfterText"], [image(1), text("a\n" + UNSHOWN)])
        self.assertEqual(self.r["unshownAfterImage"], [text("a"), image(1), text(UNSHOWN)])  # fmt: skip

    def test_an_image_that_is_not_shown_is_one_line_in_its_place(self):
        line = "[image not shown: /w/one.png: not an accepted image file name (png, jpeg, webp, gif)]"
        self.assertEqual(self.r["oneNotShown"], [text("a\n" + line + "\nb"), image(2)])
        many = "a\n[image not shown: /w/one.png: TOO_MANY_IMAGES]\nb\n[image not shown: /w/two.jpg: TOO_MANY_IMAGES]"
        self.assertEqual(self.r["noneShown"], [text(many)])
        self.assertEqual(
            self.r["notSettled"],
            [
                text(
                    "a\n[image not shown: /w/one.png: the image could not be stored]\n"
                    "b\n[image not shown: /w/two.jpg: the image could not be stored]"
                )
            ],
        )

    def test_not_shown_lines_count_toward_the_result_limit(self):
        # Invariant 1: many calls cannot carry more than the limit through the not-shown lines.
        total = self.r["manyTotal"]
        self.assertGreater(total, 2048)
        (block,) = self.r["manyNotShown"]
        body, _, last = block["text"].rpartition("\n")
        self.assertEqual(last, note(2048, total))
        self.assertEqual(len(body.encode()), 2048)
        self.assertTrue(body.startswith("[image not shown: /w/shots/number-00.png: the current model does not accept images]\n"))  # fmt: skip

    def test_a_result_without_images_is_the_one_text_block_it_was(self):
        total = len(TRACEBACK) + 4
        self.assertEqual(
            self.r["textOnly"],
            [text(TRACEBACK + "\na\n" + note(len(TRACEBACK) + 2, total))],
        )
        self.assertEqual(self.r["textOnlyUnshown"], [text("a\n" + UNSHOWN)])

    def test_the_reason_texts_are_the_sketch_texts(self):
        for reason in self.r["reasons"]:
            self.assertIn(f"= '{reason}'", SKETCH, reason)

    def test_the_prompt_carries_the_function_and_the_tools_are_still_four(self):
        self.assertEqual(self.r["prompt"].count("\n\n" + DOC + "\n"), 1)
        self.assertEqual(
            sorted(self.r["tools"]), ["complete", "execute_code", "give_up", "wait"]
        )


if __name__ == "__main__":
    unittest.main()
