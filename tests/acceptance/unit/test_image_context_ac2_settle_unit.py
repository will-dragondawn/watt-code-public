"""image-context AC-2/AC-3/AC-4 unit (R4-R7, R13, invariant 1): settleImages judges before it reads, reads a bounded amount, and stops on an abort.

The open and read functions are injected and counted, so "the host did not
read the file" is an observed zero, not an inference.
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

SCRIPT = r"""
const [settlePath, finalizePath, indexPath, oldHome] = process.argv.slice(1)
const { settleImages } = await import(settlePath)
const f = await import(finalizePath)
const preset = await import(indexPath)

const LIMITS = { maxImageBytes: 1000, maxImagesPerMessage: 3, maxMessageImageBytes: 1500, mediaTypes: ['image/png', 'image/jpeg', 'image/webp', 'image/gif'] }
class AttachmentError extends Error { constructor(code) { super('store says no, with detail'); this.code = code } }

/** One run: fake files (path -> { size, isFile, grow, failOpen, failRead }), a fake store and model. */
async function run(paths, spec = {}, options = {}) {
  const counts = { opens: [], reads: 0, closes: 0, saved: [], resolve: 0 }
  const controller = new AbortController()
  const files = {
    async open(path) {
      counts.opens.push(path)
      const file = spec[path] ?? { size: 10 }
      if (file.failOpen) throw new Error('ENOENT')
      if (options.abortAt === 'open') controller.abort()
      return {
        stat: async () => ({ isFile: file.isFile !== false, size: file.size }),
        read: async (buffer, offset, length, position) => {
          counts.reads += 1
          if (file.failRead) throw new Error('EIO')
          if (options.abortAt === 'read') controller.abort()
          // A growing file always has more; a shrunk one ends early.
          const available = file.grow ? length : Math.max(0, (file.actual ?? file.size) - position)
          const count = Math.min(length, available, file.chunk ?? length)
          buffer.fill(7, offset, offset + count)
          return count
        },
        close: async () => { counts.closes += 1; if (options.abortAt === 'close') controller.abort() },
      }
    },
  }
  const attachments = options.noAttachments ? undefined : {
    imageLimits: options.limits ?? LIMITS,
    async saveImages(inputs) {
      counts.saved.push(inputs.map(input => ({ name: input.name, mediaType: input.mediaType, bytes: input.data.length })))
      if (options.abortAt === 'save') controller.abort()
      if (options.storeError === 'plain') throw new Error('disk full at /secret/path')
      if (options.storeError !== undefined) throw new AttachmentError(options.storeError)
      return inputs.map(input => ({ attachmentId: 'sha256:' + input.name, name: input.name }))
    },
    isAttachmentError: error => error instanceof AttachmentError,
  }
  const llm = options.noLlm ? undefined : {
    async resolveModelInfo(provider, model, signal) {
      counts.resolve += 1
      counts.route = [provider, model, signal === controller.signal]
      if (options.abortAt === 'model') controller.abort()
      if (options.modelError) throw new Error('no such model')
      return 'modalities' in options ? (options.modalities === null ? {} : { inputModalities: options.modalities }) : { inputModalities: ['text', 'image'] }
    },
  }
  const ctx = { get: name => name === 'attachments' ? attachments : name === 'llm' ? llm : undefined }
  const agent = {
    session: { requestHeader: () => options.routed === false ? undefined : { config: options.route ?? { provider: 'routed', model: 'vision' } } },
    options: options.agentOptions ?? { provider: 'configured', model: 'fallback' },
  }
  const outputs = paths.flatMap(path => path.startsWith('text:') ? [{ text: path.slice(5) }] : [{ image: path }])
  let settled
  try { settled = await settleImages(ctx, agent, controller.signal, { outputs, outcome: { kind: 'ok' } }, files) } catch (error) { settled = { threw: String(error) } }
  return { settled, opens: counts.opens, reads: counts.reads, closes: counts.closes, saved: counts.saved, resolve: counts.resolve, route: counts.route }
}

// The tool itself: an abort while settling returns an interrupted result with its text.
async function tool(abort) {
  const tools = []
  preset.apply({
    tools: { register(definition) { tools.push(definition) }, restrict() {} },
    systemPrompt: new Proxy({}, { get: () => () => () => {} }),
    wattCodeRuntime: {
      ensureSession() {},
      outputLimits: async () => ({ showMaxBytes: 2048, resultMaxBytes: 2048 }),
      execute: async () => ({ unshown: true, outputs: [{ text: 'a' }, { image: '/w/one.png' }, { text: 'b' }], outcome: { kind: 'model_error', traceback: 'Traceback' } }),
      lastExecution: () => undefined,
    },
    on() {},
    effect() {},
  }, { oldHome })
  const definition = tools.find(entry => entry.name === 'execute_code')
  const controller = new AbortController()
  let saves = 0
  const services = {
    llm: { resolveModelInfo: async () => { if (abort) controller.abort(); return { inputModalities: ['text', 'image'] } } },
    attachments: { imageLimits: { ...LIMITS, mediaTypes: [] }, saveImages: async () => { saves += 1; return [] }, isAttachmentError: () => false },
  }
  const exec = {
    signal: controller.signal,
    agent: { session: { header: { id: 's', cwd: '/w' }, snapshotEvents: () => [], requestHeader: () => ({ config: { provider: 'p', model: 'm' } }) }, options: {}, ctx: { get: name => services[name] } },
  }
  let value
  let threw = null
  try { value = await definition.execute({ code: 'pass' }, exec) } catch (error) { threw = String(error) }
  return { value, threw, saves, content: threw === null ? definition.finalizeContent(exec, { value }) : null }
}

/** Bytes of every Uint8Array made by length while `work` runs. */
async function allocated(work) {
  const Real = globalThis.Uint8Array
  let bytes = 0
  globalThis.Uint8Array = class extends Real { constructor(...args) { super(...args); if (typeof args[0] === 'number') bytes += args[0] } }
  try { await work() } finally { globalThis.Uint8Array = Real }
  return bytes
}

const big = { '/w/big.png': { size: 1001 } }
console.log(JSON.stringify({
  none: await run(['text:a', 'text:b']),
  two: await run(['text:a', '/w/shots/one.png', '/w/b/Two.JPEG', '/w/c.webp'], { '/w/shots/one.png': { size: 10 }, '/w/b/Two.JPEG': { size: 20 }, '/w/c.webp': { size: 0 } }),
  routeFallback: await run(['/w/one.png'], {}, { routed: false }),
  noRoute: await run(['/w/one.png'], {}, { routed: false, agentOptions: {} }),
  badName: await run(['/w/notes.txt', '/w/one.png', '/w/noext', '/w/x.PNG.bak']),
  typeNotAllowed: await run(['/w/a.gif', '/w/one.png'], {}, { limits: { ...LIMITS, mediaTypes: ['image/png'] } }),
  textModel: await run(['/w/one.png', '/w/two.png'], {}, { modalities: ['text'] }),
  noModalities: await run(['/w/one.png'], {}, { modalities: null }),
  modelError: await run(['/w/one.png', '/w/two.png'], {}, { modelError: true }),
  noAttachments: await run(['/w/one.png'], {}, { noAttachments: true }),
  noLlm: await run(['/w/one.png'], {}, { noLlm: true }),
  tooMany: await run(['/w/1.png', '/w/2.png', '/w/3.png', '/w/4.png']),
  tooManyWithBadName: await run(['/w/1.png', '/w/2.png', '/w/3.png', '/w/4.txt']),
  exactlyMax: await run(['/w/1.png', '/w/2.png', '/w/3.png']),
  oneTooBig: await run(['/w/big.png', '/w/one.png'], big),
  atSingleLimit: await run(['/w/max.png'], { '/w/max.png': { size: 1000 } }),
  batchTooBig: await run(['/w/1.png', '/w/2.png'], { '/w/1.png': { size: 800 }, '/w/2.png': { size: 701 } }),
  batchAtLimit: await run(['/w/1.png', '/w/2.png'], { '/w/1.png': { size: 800 }, '/w/2.png': { size: 700 } }),
  notRegular: await run(['/w/pipe.png', '/w/one.png'], { '/w/pipe.png': { size: 0, isFile: false } }),
  openFails: await run(['/w/gone.png', '/w/one.png'], { '/w/gone.png': { failOpen: true } }),
  readFails: await run(['/w/bad.png', '/w/one.png'], { '/w/bad.png': { size: 10, failRead: true } }),
  growing: await run(['/w/log.png'], { '/w/log.png': { size: 100, grow: true, chunk: 30 } }),
  shrunk: await run(['/w/cut.png', '/w/one.png'], { '/w/cut.png': { size: 100, actual: 40 } }),
  storeRefuses: await run(['/w/1.png', '/w/notes.txt', '/w/2.png'], {}, { storeError: 'INVALID_IMAGE' }),
  storeBreaks: await run(['/w/1.png'], {}, { storeError: 'plain' }),
  abortAtModel: await run(['/w/1.png'], {}, { abortAt: 'model' }),
  abortAtModelError: await run(['/w/1.png'], {}, { abortAt: 'model', modelError: true }),
  abortAtOpen: await run(['/w/1.png', '/w/2.png'], {}, { abortAt: 'open' }),
  abortAtRead: await run(['/w/1.png', '/w/2.png'], {}, { abortAt: 'read' }),
  abortAtSave: await run(['/w/1.png'], {}, { abortAt: 'save' }),
  abortAtSaveError: await run(['/w/1.png'], {}, { abortAt: 'save', storeError: 'INVALID_IMAGE' }),
  abortAtClose: await run(['/w/1.png'], {}, { abortAt: 'close' }),
  batchTooBigAllocated: await allocated(() => run(['/w/1.png', '/w/2.png'], { '/w/1.png': { size: 800 }, '/w/2.png': { size: 701 } })),
  toolAborted: await tool(true),
  toolSettled: await tool(false),
  reasons: { model: f.MODEL_REASON, unknown: f.UNKNOWN_REASON, type: f.TYPE_REASON, read: f.READ_REASON, store: f.STORE_REASON },
}))
"""

INTERRUPTED = "This execution was interrupted; existing variables are kept."
UNSHOWN = "print(), help() and a bare expression do not reach you: use show_to_llm(value, size=<bytes>); for documentation, import inspect; show_to_llm(inspect.getdoc(obj), size=<bytes>)."


def ref(name: str) -> dict:
    return {"ref": {"attachmentId": "sha256:" + name, "name": name}}


@unittest.skipUnless(
    (DIST / "image-settle.js").is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class ImageContextAc2SettleUnit(unittest.TestCase):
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
                (DIST / "image-settle.js").as_uri(),
                (DIST / "finalize.js").as_uri(),
                (DIST / "index.js").as_uri(),
                old_home,
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr[-3000:])
        cls.r = json.loads(completed.stdout)
        cls.reason = {key: {"reason": value} for key, value in cls.r["reasons"].items()}

    def untouched(self, name: str) -> None:
        run = self.r[name]
        self.assertEqual((run["opens"], run["reads"], run["saved"]), ([], 0, []), name)

    def test_without_image_items_nothing_is_touched(self):
        run = self.r["none"]
        self.assertEqual(run["settled"], [])
        self.assertEqual(run["resolve"], 0)
        self.untouched("none")

    def test_images_go_to_the_store_in_one_ordered_batch_named_by_file_name(self):
        run = self.r["two"]
        self.assertEqual(run["settled"], [ref("one.png"), ref("Two.JPEG"), ref("c.webp")])  # fmt: skip
        self.assertEqual(
            run["saved"],
            [
                [
                    {"name": "one.png", "mediaType": "image/png", "bytes": 10},
                    {"name": "Two.JPEG", "mediaType": "image/jpeg", "bytes": 20},
                    {"name": "c.webp", "mediaType": "image/webp", "bytes": 0},
                ]
            ],
        )
        self.assertEqual(run["closes"], 3)
        # The model actually routed for this request, with the call's own signal.
        self.assertEqual(run["route"], ["routed", "vision", True])
        self.assertEqual(self.r["routeFallback"]["route"], ["configured", "fallback", True])  # fmt: skip

    def test_a_file_name_that_is_not_an_accepted_image_is_not_opened(self):
        run = self.r["badName"]
        self.assertEqual(
            run["settled"],
            [
                self.reason["type"],
                ref("one.png"),
                self.reason["type"],
                self.reason["type"],
            ],  # fmt: skip
        )
        self.assertEqual(run["opens"], ["/w/one.png"])
        run = self.r["typeNotAllowed"]
        self.assertEqual(run["settled"], [self.reason["type"], ref("one.png")])
        self.assertEqual(run["opens"], ["/w/one.png"])

    def test_a_model_without_image_input_opens_nothing(self):
        for name in ("textModel", "noModalities"):
            run = self.r[name]
            self.assertEqual(set(map(json.dumps, run["settled"])), {json.dumps(self.reason["model"])}, name)  # fmt: skip
            self.untouched(name)
        self.assertEqual(len(self.r["textModel"]["settled"]), 2)

    def test_an_unknown_model_opens_nothing_and_says_so_differently(self):
        for name in ("modelError", "noAttachments", "noLlm", "noRoute"):
            run = self.r[name]
            self.assertEqual(set(map(json.dumps, run["settled"])), {json.dumps(self.reason["unknown"])}, name)  # fmt: skip
            self.untouched(name)
        self.assertNotEqual(self.reason["unknown"], self.reason["model"])

    def test_one_image_over_the_batch_count_refuses_all_and_opens_none(self):
        # Invariant 1's refusal test, host half.
        run = self.r["tooMany"]
        self.assertEqual(run["settled"], [{"reason": "TOO_MANY_IMAGES"}] * 4)
        self.untouched("tooMany")
        # A name that was never a candidate does not count toward the batch.
        run = self.r["tooManyWithBadName"]
        self.assertEqual(run["settled"], [ref("1.png"), ref("2.png"), ref("3.png"), self.reason["type"]])  # fmt: skip
        run = self.r["exactlyMax"]
        self.assertEqual(run["settled"], [ref("1.png"), ref("2.png"), ref("3.png")])

    def test_a_file_over_the_single_limit_is_not_read(self):
        run = self.r["oneTooBig"]
        self.assertEqual(run["settled"], [{"reason": "IMAGE_TOO_LARGE"}, ref("one.png")])  # fmt: skip
        self.assertEqual(run["reads"], 1)
        self.assertEqual(run["saved"], [[{"name": "one.png", "mediaType": "image/png", "bytes": 10}]])  # fmt: skip
        self.assertEqual(self.r["atSingleLimit"]["settled"], [ref("max.png")])

    def test_a_batch_over_the_total_limit_reads_nothing(self):
        run = self.r["batchTooBig"]
        self.assertEqual(run["settled"], [{"reason": "IMAGES_TOO_LARGE"}] * 2)
        self.assertEqual((run["reads"], run["saved"], run["closes"]), (0, [], 2))
        self.assertEqual(self.r["batchAtLimit"]["settled"], [ref("1.png"), ref("2.png")])  # fmt: skip
        # Nothing is allocated for a batch that is refused as a whole.
        self.assertEqual(self.r["batchTooBigAllocated"], 0)

    def test_a_file_that_cannot_be_read_does_not_affect_the_others(self):
        for name, first in (("notRegular", "pipe.png"), ("openFails", "gone.png"), ("readFails", "bad.png"), ("shrunk", "cut.png")):  # fmt: skip
            run = self.r[name]
            self.assertEqual(run["settled"], [self.reason["read"], ref("one.png")], name)  # fmt: skip
            self.assertEqual(run["saved"], [[{"name": "one.png", "mediaType": "image/png", "bytes": 10}]], name)  # fmt: skip
        # A non-regular file is opened (without waiting) and never read.
        self.assertEqual(self.r["notRegular"]["reads"], 1)

    def test_a_growing_file_is_read_up_to_its_size_at_open(self):
        run = self.r["growing"]
        self.assertEqual(run["saved"], [[{"name": "log.png", "mediaType": "image/png", "bytes": 100}]])  # fmt: skip
        # 30 + 30 + 30 + 10: the reads stop at the size seen when the file was opened.
        self.assertEqual(run["reads"], 4)

    def test_a_refusing_store_gives_its_code_without_its_message(self):
        run = self.r["storeRefuses"]
        self.assertEqual(
            run["settled"],
            [
                {"reason": "INVALID_IMAGE"},
                self.reason["type"],
                {"reason": "INVALID_IMAGE"},
            ],  # fmt: skip
        )
        run = self.r["storeBreaks"]
        self.assertEqual(run["settled"], [self.reason["store"]])
        self.assertNotIn("secret", json.dumps(self.r["storeBreaks"]["settled"]))
        self.assertNotIn("detail", json.dumps(self.r["storeRefuses"]["settled"]))

    def test_an_abort_stops_settling_and_closes_what_was_opened(self):
        for name in ("abortAtModel", "abortAtModelError", "abortAtOpen", "abortAtRead", "abortAtSave", "abortAtSaveError", "abortAtClose"):  # fmt: skip
            self.assertIsNone(self.r[name]["settled"], name)
        self.untouched("abortAtModel")
        self.assertEqual((self.r["abortAtOpen"]["opens"], self.r["abortAtOpen"]["reads"], self.r["abortAtOpen"]["closes"]), (["/w/1.png"], 0, 1))  # fmt: skip
        self.assertEqual((self.r["abortAtRead"]["reads"], self.r["abortAtRead"]["saved"], self.r["abortAtRead"]["closes"]), (1, [], 2))  # fmt: skip

    def test_an_abort_while_settling_ends_the_call_as_interrupted_with_its_text(self):
        run = self.r["toolAborted"]
        self.assertIsNone(run["threw"])
        self.assertEqual(
            run["value"],
            {
                "unshown": True,
                "outputs": [{"text": "a"}, {"text": "b"}],
                "outcome": {"kind": "interrupted"},
            },  # fmt: skip
        )
        self.assertEqual(run["saves"], 0)
        self.assertEqual(run["content"], [{"type": "text", "text": f"{INTERRUPTED}\na\nb\n{UNSHOWN}"}])  # fmt: skip
        # The same call left alone settles: the image position says why it is not shown.
        settled = self.r["toolSettled"]
        self.assertEqual(settled["value"]["outcome"]["kind"], "model_error")
        self.assertEqual(
            settled["content"],
            [
                {
                    "type": "text",
                    "text": f"Traceback\na\n[image not shown: /w/one.png: {self.r['reasons']['type']}]\nb\n{UNSHOWN}",
                }
            ],  # fmt: skip
        )


if __name__ == "__main__":
    unittest.main()
