// @ts-nocheck -- run by tsx inside a temp dir whose node_modules symlink the target
// DSH packages (f1_env.py builds it per run); the bare imports below do not resolve
// in this repository tree, so this helper is deliberately outside any tsc project.
/**
 * image-context target-DSH harness: the real watt-code preset and host plugins,
 * a real runtime, the target's local attachment store and image-offload plugin,
 * driven by its MockAdapter (which declares image input and records requests).
 * Scenarios:
 *
 *   blocks    AC-1: text and image blocks in call order, the stored references
 *   refused   AC-2: every way an image is not shown, word for word
 *   pipe      AC-3: a path that became a FIFO before the cell ended
 *   limits    AC-4: one image over the store's batch count; the result limit
 *   swap      AC-5: a cycle with an image is swapped out and rebuilt from the log
 */
import { Context } from '@deepseek-ai/cordis'
import Loader from '@deepseek-ai/cordis-plugin-loader'
import Group from '@deepseek-ai/cordis-plugin-group'
import LlmRuntime, { createUserMessage } from '@deepseek-ai/dsh-llm'
import SessionStore from '@deepseek-ai/dsh-session'
import SessionProjectionRegistry from '@deepseek-ai/dsh-session-projection'
import SystemPrompt from '@deepseek-ai/dsh-system-prompt'
import ToolRuntime from '@deepseek-ai/dsh-tools'
import * as NativeToolExecutor from '@deepseek-ai/dsh-tool-executor-native'
import AgentRegistry from '@deepseek-ai/dsh-agent'
import AgentLoop from '@deepseek-ai/dsh-agent-loop'
import AgentPresets from '@deepseek-ai/dsh-agent-preset-registry'
import SubprocessLocal from '@deepseek-ai/dsh-subprocess-local'
import Storage from '@deepseek-ai/dsh-storage'
import * as StorageJson from '@deepseek-ai/dsh-storage-json'
import * as StorageDomain from '@deepseek-ai/dsh-storage-domain'
import SandboxLocal from '@deepseek-ai/dsh-sandbox-local'
import CredentialsLocal from '@deepseek-ai/dsh-credentials-local'
import TypertRegistry from '@deepseek-ai/dsh-typert-registry'
import AttachmentLocal from '@deepseek-ai/dsh-attachment-local'
import * as ImageOffload from '@deepseek-ai/dsh-compaction-image-offload'
import { brandString } from '@deepseek-ai/dsh-brand'
import { createRequire } from 'node:module'
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { pathToFileURL } from 'node:url'

const made: string[] = []
const temp = (prefix: string) => { const dir = mkdtempSync(join(tmpdir(), prefix)); made.push(dir); return dir }
const scenario = process.argv[2]
const target = process.env.WATT_CODE_TARGET_DSH
const artifact = process.env.F1_ARTIFACT
const python = process.env.F1_PYTHON
const oldHome = process.env.F1_OLD_HOME
const hostArtifact = process.env.F1_HOST
const home = process.env.DSH_HOME
const dist = dirname(artifact)
const { MockAdapter, toolCallResponse } = await import(pathToFileURL(join(target, 'packages/core/agent-loop/tests/mock-adapter.ts')).href)
const { foldLedger } = await import(pathToFileURL(join(dist, 'swap-ledger.js')).href)
const { BASE_PROBE_INSTRUCTION } = await import(pathToFileURL(join(dist, 'swap-base-probe.js')).href)
const { SWAP_SOURCE_KIND } = await import(pathToFileURL(join(dist, 'swap.js')).href)
const { renderSwappedOut } = await import(pathToFileURL(join(dist, 'swapped-out.js')).href)
const sharp = createRequire(join(target, 'packages/attachment/attachment-local/package.json'))('sharp')

const WINDOW = 10000
const textOf = message => (message.content ?? []).map(block => block.type === 'text' ? block.text : `<${block.type}>`).join('')
const isProbe = options => options.messages.some(message => message.role === 'user' && textOf(message) === BASE_PROBE_INSTRUCTION)
const usage = input => ({ type: 'usage', usage: { inputTokens: input, outputTokens: 5 } })
const withUsage = (chunks, input) => chunks.map(chunk => chunk.type === 'usage' ? usage(input) : chunk)
const say = (input, text = 'thinking') => [
  { type: 'block-start', index: 0, blockType: 'text' },
  { type: 'text-delta', index: 0, text },
  { type: 'block-end', index: 0, block: { type: 'text', text } },
  usage(input),
  { type: 'finish', reason: { kind: 'stop' } },
]
const run = (input, id, code) => withUsage(toolCallResponse(id, 'execute_code', { code }), input)
const done = (input, id) => withUsage(toolCallResponse(id, 'complete', { content: 'done' }), input)

class ScriptedAdapter extends MockAdapter {
  normal = []
  modalities = ['text', 'image']
  /** When this file exists, the next model-info lookup removes it and fails: a cell creates it, so the lookup is the settling one. */
  failMarker = undefined
  onRequest = undefined
  override async resolveModel(provider, model) {
    if (this.failMarker !== undefined && existsSync(this.failMarker)) {
      rmSync(this.failMarker)
      throw new Error('model info unavailable')
    }
    return { ...await super.resolveModel(provider, model), inputModalities: this.modalities, context: { contextWindow: WINDOW } }
  }
  override async * stream(options) {
    if (!isProbe(options)) { this.normal.push(options); this.onRequest?.(options); yield* super.stream(options); return }
    yield { type: 'usage', usage: { inputTokens: 200, cacheReadTokens: 800, outputTokens: 1 } }
    yield { type: 'finish', reason: { kind: 'stop' } }
  }
}

async function boot(sessionId, replies, { attachmentConfig = {}, seed, runtime = true } = {}) {
  const cwd = temp('ic-cwd-')
  const ctx = new Context()
  ctx.baseUrl = pathToFileURL(join(target, 'packages/bundle/web-app/')).href
  await ctx.plugin(Loader)
  ctx.loader.builtins.group = Group
  await ctx.plugin(LlmRuntime)
  await ctx.plugin(SessionStore)
  await ctx.plugin(SessionProjectionRegistry)
  await ctx.plugin(SystemPrompt, { personaPrefix: '' })
  await ctx.plugin(ToolRuntime)
  await ctx.plugin(NativeToolExecutor)
  await ctx.plugin(AgentRegistry)
  await ctx.plugin(AgentLoop, { agents: [] })
  await ctx.plugin(SubprocessLocal)
  await ctx.plugin(Storage)
  await ctx.plugin(StorageJson, { root: join(home, 'storage') })
  await ctx.plugin(StorageDomain, { backend: 'json' })
  await ctx.plugin(SandboxLocal, {})
  ctx.provide('sandboxPolicy', { resolve: () => ({ mode: 'workspace-write' }) })
  await ctx.plugin(CredentialsLocal, { watch: false })
  await ctx.plugin(TypertRegistry)
  await ctx.plugin(AttachmentLocal, { dshHome: home, ...attachmentConfig })
  await ctx.plugin(ImageOffload)
  const host = await import(pathToFileURL(hostArtifact).href)
  await ctx.plugin({ name: 'watt-code-runtime-host', inject: host.inject, apply: host.apply }, { python, oldHome })
  await ctx.plugin(AgentPresets, { default: 'watt-code' })
  const adapter = new ScriptedAdapter(replies)
  ctx.llm.registerAdapter(['mock'], adapter)
  await ctx.plugin({
    inject: ['agentPresets'],
    async* apply(child) {
      yield await child.agentPresets.register({ id: 'watt-code', plugins: [{ id: 'ic-agent', name: artifact, config: { python, oldHome } }] })
    },
  })
  const handle = await ctx.agents.create({
    sessionId: brandString(sessionId),
    agentOptions: { provider: 'mock', model: 'mock' },
    meta: runtime ? { cwd } : { cwd, parentSession: brandString('ic-parent') },
    ...seed === undefined ? {} : { seed },
    setup: async (agentCtx) => { await ctx.agentPresets.mount(agentCtx, 'watt-code') },
  })
  if (runtime) await ctx.wattCodeRuntime.awaitAutoPrepare(sessionId)
  return { ctx, adapter, agent: handle.agent, session: handle.agent.session, cwd, rpc: ctx.wattCodeRuntimeRpc }
}

async function send(h, text) {
  const idle = h.agent.whenIdle()
  h.agent.followup(createUserMessage({ content: [{ type: 'text', text }], source: { kind: 'user' } }))
  await idle
}
const settle = (ms = 300) => new Promise(resolve => setTimeout(resolve, ms))
const events = h => h.session.snapshotEvents()
/** A tool result's blocks without the context line that opens an execute_code result (invariant 1). */
const CONTEXT_LINE = /^\[context at the start of this step: [\d,]+ \/ [\d,]+ tokens\]\n$/
const contextOf = content => content?.[0]?.type === 'text' && CONTEXT_LINE.test(content[0].text) ? content[0].text : null
const output = content => contextOf(content) === null ? content ?? [] : content.slice(1)
const blocksOf = message => (message.content ?? []).map(block => block.type === 'text' ? { type: 'text', text: block.text } : block)
const toolMessages = request => request.messages.filter(message => message.role === 'tool')
function attachmentFiles() {
  const root = join(home, 'attachments')
  if (!existsSync(root)) return []
  const walk = dir => readdirSync(dir).flatMap((name) => { const path = join(dir, name); return statSync(path).isDirectory() ? walk(path) : [path.slice(root.length)] })
  return walk(root).sort()
}
async function png(path, width, height, color) {
  await sharp({ create: { width, height, channels: 3, background: color } }).png().toFile(path)
}
async function jpg(path, width, height, color) {
  await sharp({ create: { width, height, channels: 3, background: color } }).jpeg().toFile(path)
}
const turnEnds = h => events(h).filter(event => event.type === 'turn/end').map(event => event.data.reason)


const INFO = '🔵 [INFO] '
let turns = 0
/** One turn: the model runs `code`, then completes. Returns the tool result it was sent and how long the call took. */
async function turn(h, code, { input = 2000, before, after } = {}) {
  turns += 1
  const call = `e${turns}`
  h.adapter.script.push(run(input, call, code), done(input + 100, `c${turns}`))
  const filesBefore = attachmentFiles()
  before?.()
  await send(h, `task ${turns}`)
  after?.()
  await settle()
  const request = h.adapter.normal.findLast(options => options.messages.some(message => message.role === 'tool' && message.toolCallId === call))
  const message = request.messages.find(entry => entry.role === 'tool' && entry.toolCallId === call)
  const log = events(h)
  const result = log.find(event => event.type === 'tool/result' && event.data.message.toolCallId === call)
  const called = log.findLast(event => event.type === 'tool/call' && event.seq < result.seq)
  return {
    context: contextOf(message.content),
    blocks: blocksOf({ content: output(message.content) }),
    kinds: output(message.content).map(block => block.type),
    texts: output(message.content).filter(block => block.type === 'text').map(block => block.text),
    refs: message.content.filter(block => block.type === 'image').map(block => block.attachment),
    logged: output(result.data.message.content),
    isError: result.data.message.isError,
    ms: result.time - called.time,
    newFiles: attachmentFiles().filter(name => !filesBefore.includes(name)).length,
  }
}
const limitsOf = h => h.ctx.wattCodeRuntime.limits
const setLimit = (h, resultMaxBytes) => limitsOf(h).set({ v: 1, showMaxBytes: 2048, resultMaxBytes })
const dims = ref => ref.originalDimensions ?? { width: ref.width, height: ref.height }

const scenarios = {}

scenarios.blocks = async function () {
  const h = await boot('ic-blocks', [])
  await png(join(h.cwd, 'one.png'), 320, 200, '#ff0000')
  // Larger than the store's normalized size, so the reference carries originalDimensions.
  await jpg(join(h.cwd, 'two.jpg'), 3000, 2500, '#00ff00')
  const body = 'show_to_llm("a", size=10)\nimage_to_llm("one.png")\nshow_to_llm("b", size=10)\nimage_to_llm("two.jpg")'
  const ok = await turn(h, body)
  const raised = await turn(h, `${body}\nraise ValueError("boom")`)
  const plain = await turn(h, 'show_to_llm("a", size=10)\nshow_to_llm("b", size=10)')
  const out = {
    services: { attachments: h.ctx.get('attachments') !== undefined, llm: h.ctx.get('llm') !== undefined },
    ok: { kinds: ok.kinds, texts: ok.texts, names: ok.refs.map(ref => ref.name), dims: ok.refs.map(dims), media: ok.refs.map(ref => ref.mediaType), newFiles: ok.newFiles, loggedSame: JSON.stringify(ok.logged) === JSON.stringify(ok.blocks), isError: ok.isError },
    raised: { kinds: raised.kinds, texts: raised.texts, sameRefs: JSON.stringify(raised.refs) === JSON.stringify(ok.refs), newFiles: raised.newFiles },
    plain: plain.blocks,
    plainContext: plain.context,
    stored: attachmentFiles(),
    ids: ok.refs.map(ref => ref.attachmentId),
    turnEnds: turnEnds(h).map(reason => reason.kind),
  }
  await h.ctx.fiber.dispose()
  return out
}

scenarios.refused = async function () {
  const good = async dir => { await png(join(dir, 'good.png'), 64, 64, '#0000ff') }
  const h = await boot('ic-refused', [])
  await good(h.cwd)
  writeFileSync(join(h.cwd, 'notes.txt'), 'plain text')
  writeFileSync(join(h.cwd, 'fake.png'), 'this is not an image\n')
  mkdirSync(join(h.cwd, 'folder'))
  const out = { cwd: h.cwd }
  out.caught = await turn(h, [
    'seen = []',
    'for name, kind in (("nope.png", FileNotFoundError), ("folder", IsADirectoryError)):',
    '    try:',
    '        image_to_llm(name)',
    '    except kind as error:',
    '        seen.append(type(error).__mro__[1].__name__)',
    'show_to_llm(repr(seen), size=200)',
  ].join('\n'))
  out.badName = await turn(h, 'show_to_llm("t", size=10)\nimage_to_llm("notes.txt")')
  out.notAnImage = await turn(h, 'show_to_llm("t", size=10)\nimage_to_llm("fake.png")')
  out.oneBadSpoilsTheBatch = await turn(h, 'image_to_llm("good.png")\nshow_to_llm("t", size=10)\nimage_to_llm("fake.png")')
  h.adapter.modalities = ['text']
  out.textModel = await turn(h, 'show_to_llm("t", size=10)\nimage_to_llm("good.png")')
  h.adapter.modalities = ['text', 'image']
  h.adapter.failMarker = join(h.cwd, 'fail-model')
  out.unknownModel = await turn(h, 'show_to_llm("t", size=10)\nimage_to_llm("good.png")\nopen("fail-model", "w").close()')
  out.markerUsed = !existsSync(h.adapter.failMarker)
  out.goodStillWorks = await turn(h, 'image_to_llm("good.png")')
  await h.ctx.fiber.dispose()
  // A store whose single-image limit is the good image's size: one byte more is refused unread.
  const size = statSync(join(h.cwd, 'good.png')).size
  const small = await boot('ic-refused-small', [], { attachmentConfig: { maxImageBytes: size } })
  await good(small.cwd)
  writeFileSync(join(small.cwd, 'big.png'), Buffer.concat([readFileSync(join(small.cwd, 'good.png')), Buffer.alloc(1)]))
  out.smallCwd = small.cwd
  out.overSingleLimit = await turn(small, 'image_to_llm("good.png")\nimage_to_llm("big.png")')
  await small.ctx.fiber.dispose()
  return out
}

scenarios.pipe = async function () {
  const h = await boot('ic-pipe', [])
  await png(join(h.cwd, 'p.png'), 64, 64, '#0000ff')
  await png(join(h.cwd, 'good.png'), 32, 32, '#00ffff')
  const out = { cwd: h.cwd }
  out.swapped = await turn(h, 'import os\nimage_to_llm("p.png")\nimage_to_llm("good.png")\nos.remove("p.png")\nos.mkfifo("p.png")\nshow_to_llm("t", size=10)')
  await h.ctx.fiber.dispose()
  return out
}

scenarios.limits = async function () {
  const h = await boot('ic-limits', [])
  const max = h.ctx.attachments.imageLimits.maxImagesPerMessage
  // Distinct images: each would be its own object in the store.
  // A long directory name, so one line per image is over the 2048-byte result limit wherever the temp directory is.
  const dir = 'screenshots-of-a-long-browser-walk-through-every-panel-of-the-application'
  mkdirSync(join(h.cwd, dir))
  for (let index = 0; index <= max; index += 1) await png(join(h.cwd, dir, `n${String(index).padStart(2, '0')}.png`), 8 + index, 8, '#102030')
  const calls = count => Array.from({ length: count }, (_, index) => `image_to_llm("${dir}/n${String(index).padStart(2, '0')}.png")`).join('\n')
  const out = { cwd: h.cwd, dir, max }
  await setLimit(h, 131072)
  out.oneOver = await turn(h, calls(max + 1))
  out.exactly = await turn(h, calls(max))
  await setLimit(h, 2048)
  out.linesOverLimit = await turn(h, calls(max + 1))
  // The sketch's second example: the text limit falls inside "a"; both images still show, after the truncation line.
  out.textOverLimit = await turn(h, `show_to_llm("a" * 1500, size=1500)\nimage_to_llm("${dir}/n00.png")\nshow_to_llm("b", size=10)\nimage_to_llm("${dir}/n01.png")\nraise ValueError("${'x'.repeat(800)}")`)
  await h.ctx.fiber.dispose()
  return out
}

scenarios.swap = async function () {
  const h = await boot('ic-swap', [])
  await png(join(h.cwd, 'one.png'), 320, 200, '#ff0000')
  const code = 'show_to_llm("a", size=10)\nimage_to_llm("one.png")\nshow_to_llm("b", size=10)'
  // Turn 1: the image cell at 2,000; then 3,500 / 5,000 / 6,500 -> a swap; then 6,200. Turn 2 shows the image again.
  h.adapter.script.push(run(2000, 'e1', code), say(3500), say(5000), say(6500), done(6200, 'c1'), run(3000, 'e2', code), done(3300, 'c2'))
  await h.rpc.manage({ v: 2, method: 'setSwapSettings', settings: { v: 2, highPercent: 60, lowPercent: 30, keepCycles: 1 } })
  const atRequest = []
  h.adapter.onRequest = (options) => { atRequest.push({ snapshot: structuredClone(events(h)), messages: structuredClone(options.messages) }) }
  await send(h, 'first task')
  await settle()
  const prunes = events(h).filter(event => event.type === 'compaction/prune').map(event => event.data)
  const imageResult = events(h).find(event => event.type === 'tool/result' && event.data.message.content.some(block => block.type === 'image'))
  const swapIndex = atRequest.findIndex(entry => entry.snapshot.some(event => event.type === 'compaction/prune'))
  const swapRequest = atRequest[swapIndex]
  const rebuilt = h.ctx.sessions.create(brandString('ic-swap-rebuilt'), { seed: swapRequest.snapshot }).deriveMessages()
  const swapSeqs = new Set(swapRequest.snapshot.filter((event, index, all) => event.type === 'compaction/prune' || (event.type === 'user/message' && event.data.source.kind === SWAP_SOURCE_KIND && all[index - 1]?.type === 'compaction/prune')).map(event => event.seq))
  const withoutSwap = h.ctx.sessions.create(brandString('ic-swap-unswapped'), { seed: swapRequest.snapshot.slice(0, Math.min(...swapSeqs)) }).deriveMessages()
  const hasImage = messages => messages.some(message => (message.content ?? []).some(block => block.type === 'image'))
  const rendered = renderSwappedOut(events(h)) ?? ''
  const lines = rendered.split('\n')
  const marker = lines.indexOf('[image]')
  const out = {
    turnEnds: turnEnds(h).map(reason => reason.kind),
    prunes: prunes.length,
    imageResultShadowed: prunes.some(prune => prune.shadowedSeqs.includes(imageResult.seq)),
    imageBeforeSwap: hasImage(atRequest[swapIndex - 1].messages),
    imageAfterSwap: hasImage(swapRequest.messages),
    rebuiltEqualsLive: JSON.stringify(rebuilt) === JSON.stringify(swapRequest.messages),
    controlWithoutSwapDetected: JSON.stringify(withoutSwap) !== JSON.stringify(swapRequest.messages),
    controlInMemoryDropDetected: JSON.stringify(rebuilt) !== JSON.stringify(swapRequest.messages.slice(0, -1)),
    swappedOutAround: marker < 0 ? null : lines.slice(marker - 1, marker + 2),
    swappedOutHasCall: rendered.includes('image_to_llm("one.png")'),
  }
  await send(h, 'second task')
  await settle()
  const again = h.adapter.normal.at(-1).messages.findLast(message => message.role === 'tool' && message.content.some(block => block.type === 'image'))
  out.shownAgain = again === undefined ? null : output(again.content).map(block => block.type)
  out.sameObject = again?.content.find(block => block.type === 'image').attachment.attachmentId === imageResult.data.message.content.find(block => block.type === 'image').attachment.attachmentId
  out.turnEndsAfter = turnEnds(h).map(reason => reason.kind)
  await h.ctx.fiber.dispose()
  return out
}

const fn = scenarios[scenario]
if (fn === undefined) throw new Error(`unknown scenario ${scenario}`)
let out
try { out = await fn() } finally { for (const dir of made) rmSync(dir, { recursive: true, force: true }) }
process.stdout.write(`${JSON.stringify(out)}\n`)
process.exit(0)
