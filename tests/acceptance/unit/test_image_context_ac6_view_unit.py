"""image-context AC-6 unit (R10): the execute_code row shows a result with images block by block, images as thumbnails loaded by DSH's loader."""

import json
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
CLIENT = ROOT / "packages" / "dsh-plugin" / "dist" / ".client" / "client"
MODULE = CLIENT / "execute-code-view.js"
INDEX = ROOT / "packages" / "dsh-plugin" / "src" / "client" / "index.ts"

SCRIPT = r"""
// Hooks are stubbed: useState returns the preset state for its position (or the initial value),
// useEffect runs at once, and every setter call is recorded.
let preset = []
let position = 0
const sets = []
const stubs = {
  react: {
    createElement: (type, props, ...children) => ({ type: typeof type === 'function' ? type.name : type, props: props ?? {}, children: children.flat() }),
    useState: (initial) => { const index = position++; const value = index in preset ? preset[index] : typeof initial === 'function' ? initial() : initial; return [value, next => { sets.push([index, next]) }] },
    useEffect: (effect) => { effect() },
  },
  '@deepseek-ai/dsh-client-ui-primitives': { CodeBlock: function CodeBlock() {}, ImageLightbox: function ImageLightbox() {} },
}
const source = require('fs').readFileSync(process.argv[1], 'utf8')
const module_ = { exports: {} }
new Function('require', 'exports', 'module', source)(request => stubs[request], module_.exports, module_)
const view = module_.exports
const find = (node, type) => node === null || typeof node !== 'object' ? []
  : [...(node.type === type ? [node] : []), ...node.children.flatMap(child => find(child, type))]
const loadImage = async attachment => `blob:${attachment.attachmentId}`
const ref = n => ({ attachmentId: `sha256:${n}`, name: `img${n}.png` })
const render = content => view.ExecuteCodeView({ phase: 'result', block: { args: { code: 'x' }, content }, useDisclosure: () => ({ expanded: true, toggle() {} }), loadImage })
// The output area: everything after the code block, as text or the thumbnails of one run of images.
const shape = node => node.children.filter(child => child !== null && typeof child === 'object' && child.type !== 'button' && child.type !== 'CodeBlock')
  .map(child => child.type === 'pre' ? child.children.join('') : child.children.map(inner => ({ type: inner.type, name: inner.props.attachment.name, sameLoader: inner.props.loadImage === loadImage })))
const mixed = [{ type: 'text', text: 'a' }, { type: 'image', attachment: ref(1) }, { type: 'text', text: 'b' }, { type: 'image', attachment: ref(2) }, { type: 'image', attachment: ref(3) }]
const thumb = (states, props) => { preset = states; position = 0; sets.length = 0; const node = view.ImageThumbnail(props); return { node, sets: sets.map(([index, next]) => [index, next]) } }
const loading = thumb([], { attachment: ref(1), loadImage })
await Promise.resolve()
const loadedSets = sets.map(([index, next]) => [index, next])
const cached = thumb([], { attachment: ref(1), loadImage: Object.assign(loadImage, { peek: () => 'blob:cached' }) })
const shown = thumb(['blob:x', false, false], { attachment: ref(1), loadImage })
const button = find(shown.node, 'button')[0]
sets.length = 0
button.props.onClick()
const clickSets = sets.map(([index, next]) => [index, next])
const opened = thumb(['blob:x', false, true], { attachment: ref(1), loadImage })
const failing = thumb([], { attachment: ref(2), loadImage: () => Promise.reject(new Error('no')) })
await Promise.resolve(); await Promise.resolve()
const failedSets = sets.map(([index, next]) => [index, next])
console.log(JSON.stringify({
  mixed: shape(render(mixed)),
  textOnly: shape(render([{ type: 'text', text: 'a' }, { type: 'text', text: 'b' }])),
  imageOnly: shape(render([{ type: 'image', attachment: ref(1) }])),
  runs: view.runsOf({ content: [{ type: 'text', text: '' }, ...mixed] }),
  loadingText: loading.node.children.join(''),
  loadedSets,
  cachedImg: find(cached.node, 'img').map(node => node.props.src),
  shownImg: find(shown.node, 'img').map(node => ({ src: node.props.src, alt: node.props.alt, maxHeight: node.props.style.maxHeight })),
  shownButton: { label: button.props['aria-label'], title: button.props.title },
  shownLightbox: find(shown.node, 'ImageLightbox').length,
  clickSets,
  openedLightbox: find(opened.node, 'ImageLightbox').map(node => ({ src: node.props.src, alt: node.props.alt })),
  failedSets,
  failedText: thumb([null, true, false], { attachment: ref(2), loadImage }).node.children.join(''),
  noLoader: thumb([], { attachment: ref(2) }).node.children.join(''),
}))
"""


def thumb(n: int) -> dict:
    return {"type": "ImageThumbnail", "name": f"img{n}.png", "sameLoader": True}


@unittest.skipUnless(
    MODULE.is_file(), "plugin artifacts are missing; run scripts/build.py"
)
class ImageContextAc6ViewUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            ["node", "-e", "(async () => {" + SCRIPT + "})()", str(MODULE)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        cls.r = json.loads(completed.stdout)

    def test_blocks_are_shown_in_order_with_neighbouring_images_side_by_side(self):
        self.assertEqual(self.r["mixed"], ["a", [thumb(1)], "b", [thumb(2), thumb(3)]])
        self.assertEqual(self.r["imageOnly"], [[thumb(1)]])
        self.assertEqual(self.r["runs"][0], {"text": "a"})

    def test_a_result_without_images_is_the_one_text_area_it_was(self):
        self.assertEqual(self.r["textOnly"], ["ab"])

    def test_a_thumbnail_loads_through_dshs_loader(self):
        self.assertEqual(self.r["loadingText"], "Loading img1.png…")
        self.assertEqual(self.r["loadedSets"], [[0, "blob:sha256:1"]])
        self.assertEqual(self.r["cachedImg"], ["blob:cached"])

    def test_a_loaded_thumbnail_is_height_limited_and_opens_the_original(self):
        self.assertEqual(self.r["shownImg"], [{"src": "blob:x", "alt": "img1.png", "maxHeight": 160}])  # fmt: skip
        self.assertEqual(self.r["shownButton"], {"label": "Open img1.png", "title": "img1.png"})  # fmt: skip
        self.assertEqual(self.r["shownLightbox"], 0)
        self.assertEqual(self.r["clickSets"], [[2, True]])
        self.assertEqual(self.r["openedLightbox"], [{"src": "blob:x", "alt": "img1.png"}])  # fmt: skip

    def test_an_image_that_cannot_be_loaded_says_so(self):
        # Earlier stub renders finish their loads into the same list; the failing one is the last.
        self.assertEqual(self.r["failedSets"][-1], [1, True])
        self.assertEqual(self.r["failedText"], "Could not load img2.png")
        self.assertEqual(self.r["noLoader"], "Could not load img2.png")

    def test_the_row_does_not_declare_dshs_image_slot(self):
        # A slot has one declaring entry (read_image's row); a second declaration stops the whole client plugin.
        self.assertNotIn("tool.call.images", INDEX.read_text(encoding="utf-8"))
        self.assertNotIn("children:", MODULE.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
