// @ts-nocheck -- run by tsx inside a temp dir whose node_modules symlink the target
// DSH packages (f1_env.py builds it per run); the bare imports below do not resolve
// in this repository tree, so this helper is deliberately outside any tsc project.
/**
 * system-prompt-slots target-DSH harness: the real watt-code preset and host
 * plugins on the target's packages, the target's MockAdapter as the model.
 * Slots are applied through the host's management RPC, exactly as the client
 * does. Scenarios:
 *
 *   apply-in-history / apply-leading   AC-1 and the integration half of AC-3
 *                                      on both system prompt update routes
 *   restart       AC-2: sent slots survive a restart without re-reading the
 *                 file; applied-but-not-sent with the file kept and changed
 *   fork          AC-2: a fork shows and sends what its source sent
 *   preset        AC-4: preset slots, a missing preset file, the default preset
 *   swap          R5: after a mid-session apply, swap-out still moves cycles
 *                 from before and after it
 */

import { Context } from '@deepseek-ai/cordis'
import Loader from '@deepseek-ai/cordis-plugin-loader'
import Group from '@deepseek-ai/cordis-plugin-group'
import LlmRuntime, { createUserMessage } from '@deepseek-ai/dsh-llm'
import SessionStore, { buildForkSeed } from '@deepseek-ai/dsh-session'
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
import { brandString } from '@deepseek-ai/dsh-brand'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { pathToFileURL } from 'node:url'

/** Directories the scenario makes; removed when it ends, pass or fail. */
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
const { SYSTEM_PROMPT } = await import(pathToFileURL(artifact).href)

const WINDOW = 10000
const textOf = message => (message.content ?? []).map(block => block.type === 'text' ? block.text : `<${block.type}>`).join('')
const isProbe = options => options.messages.some(message => message.role === 'user' && textOf(message) === BASE_PROBE_INSTRUCTION)

/** A plain reply with a scripted input usage (it is steered, so the turn goes on). */
const say = (input, text = 'thinking') => [
  { type: 'block-start', index: 0, blockType: 'text' },
  { type: 'text-delta', index: 0, text },
  { type: 'block-end', index: 0, block: { type: 'text', text } },
  { type: 'usage', usage: { inputTokens: input, outputTokens: 5 } },
  { type: 'finish', reason: { kind: 'stop' } },
]
let calls = 0
/** A `complete` call: the turn ends. */
const done = (input = 1000) => toolCallResponse(`c${String(++calls)}`, 'complete', { content: 'done' })
  .map(chunk => chunk.type === 'usage' ? { type: 'usage', usage: { inputTokens: input, outputTokens: 5 } } : chunk)

class ScriptedAdapter extends MockAdapter {
  normal = []
  override async resolveModel(provider, model) { return { ...await super.resolveModel(provider, model), context: { contextWindow: WINDOW } } }
  override async * stream(options) {
    if (isProbe(options)) {
      yield { type: 'usage', usage: { inputTokens: 500, outputTokens: 1 } }
      yield { type: 'finish', reason: { kind: 'stop' } }
      return
    }
    this.normal.push(options)
    yield* super.stream(options)
  }
}

async function boot(sessionId, replies, { cwd, seed, route = 'in-history', slots } = {}) {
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
  // The host reads each session's mode from sandboxPolicy (runtime-permissions R1). A stand-in:
  // every session is workspace-write, and requests carry no policy context.
  ;(ctx as unknown as { provide(name: string, value: unknown): void }).provide('sandboxPolicy', { resolve: () => ({ mode: 'workspace-write' }) })
  // service-relay: the host keeps registered header values in the DSH credential store.
  await ctx.plugin(CredentialsLocal, { watch: false })
  await ctx.plugin(TypertRegistry)
  const host = await import(pathToFileURL(hostArtifact).href)
  await ctx.plugin({ name: 'watt-code-runtime-host', inject: host.inject, apply: host.apply }, { python, oldHome })
  await ctx.plugin(AgentPresets, { default: 'watt-code' })
  const adapter = new ScriptedAdapter(replies)
  if (route === 'in-history') adapter.systemPromptUpdate = 'in-history'
  ctx.llm.registerAdapter(['mock'], adapter)
  const config = { python, oldHome, ...slots === undefined ? {} : { slots } }
  await ctx.plugin({
    inject: ['agentPresets'],
    async* apply(child) {
      yield await child.agentPresets.register({ id: 'watt-code', plugins: [{ id: 'sps-agent', name: artifact, config }] })
    },
  })
  const handle = await ctx.agents.create({
    sessionId: brandString(sessionId),
    agentOptions: { provider: 'mock', model: 'mock' },
    meta: { cwd },
    ...seed === undefined ? {} : { seed },
    setup: async (agentCtx) => { await ctx.agentPresets.mount(agentCtx, 'watt-code') },
  })
  // runtime-auto-create: a new session gets a runtime; let it settle so the home's leftovers are known.
  await ctx.wattCodeRuntime.awaitAutoPrepare(sessionId)
  const rpc = ctx.wattCodeRuntimeRpc
  const h = { ctx, adapter, agent: handle.agent, session: handle.agent.session, rpc, sessionId }
  h.slots = async (method, slots) => (await rpc.manage({ v: 2, method, sessionId, ...slots === undefined ? {} : { slots } })).value
  return h
}

async function send(h, text) {
  const idle = h.agent.whenIdle()
  h.agent.followup(createUserMessage({ content: [{ type: 'text', text }], source: { kind: 'user' } }))
  await idle
}
const settle = (ms = 300) => new Promise(resolve => setTimeout(resolve, ms))
const events = h => h.session.snapshotEvents()
const project = () => temp('sps-cwd-')
/** The system messages of the newest model request. */
const requestSystem = h => h.adapter.normal.at(-1).messages.filter(message => message.role === 'system').map(textOf)
/** Non-empty system nodes on the model-visible surface, with their surface position. */
function surfaceSystem(h) {
  const list = events(h)
  const nodes = [...h.session.surface.nodes]
  return nodes.flatMap((seq, position) => {
    const event = list.find(item => item.seq === seq)
    if (event?.type !== 'system/message') return []
    const text = textOf(event.data.message)
    return text === '' ? [] : [{ position, text }]
  })
}
const header = (index, source) => `\n===== additional section ${String(index)}: ${source} =====\n`
/** Orders 10, 20, ... by position: every slot must carry one (service-instructions-prompt R1). */
const o = slots => slots.map((slot, index) => ({ ...slot, order: (index + 1) * 10 }))

const scenarios = {
  async apply(route) {
    const cwd = project()
    writeFileSync(join(cwd, 'role.md'), 'You review code.\n')
    const h = await boot(`sps-apply-${route}`, [done(), done(), done(), done()], { cwd, route })
    const first = await h.slots('slots.apply', o([{ kind: 'text', text: 'Be terse.' }, { kind: 'file', path: 'role.md' }]))
    await send(h, 'one')
    const one = { request: requestSystem(h), surface: surfaceSystem(h) }
    writeFileSync(join(cwd, 'role.md'), 'You write tests')
    const second = await h.slots('slots.apply', o([{ kind: 'file', path: 'role.md' }]))
    await send(h, 'two')
    const two = { request: requestSystem(h), surface: surfaceSystem(h) }
    const refused = await h.slots('slots.apply', o([{ kind: 'text', text: 'never' }, { kind: 'file', path: 'missing.md' }]))
    await send(h, 'three')
    const three = { request: requestSystem(h), surface: surfaceSystem(h) }
    await h.ctx.fiber.dispose()
    // Without slots the prompt is the fixed text alone.
    const plain = await boot(`sps-plain-${route}`, [done()], { cwd: project(), route })
    await send(plain, 'hello')
    const none = { request: requestSystem(plain), surface: surfaceSystem(plain), get: await plain.slots('slots.get') }
    await plain.ctx.fiber.dispose()
    return {
      first, second, refused, one, two, three, none,
      expectedOne: SYSTEM_PROMPT + header(1, 'text') + 'Be terse.\n' + header(2, 'role.md') + 'You review code.\n',
      expectedTwo: SYSTEM_PROMPT + header(1, 'role.md') + 'You write tests\n',
      systemPrompt: SYSTEM_PROMPT,
    }
  },

  async restart() {
    const cwd = project()
    writeFileSync(join(cwd, 'role.md'), 'Sent version.\n')
    const h = await boot('sps-restart', [done()], { cwd })
    await h.slots('slots.apply', o([{ kind: 'text', text: 'Be terse.' }, { kind: 'file', path: 'role.md' }]))
    await send(h, 'one')
    const sent = requestSystem(h)
    const log = structuredClone(events(h))
    await h.ctx.fiber.dispose()
    writeFileSync(join(cwd, 'role.md'), 'Edited while DSH was down.\n')
    const again = await boot('sps-restart', [done()], { cwd, seed: log })
    const shown = await again.slots('slots.get')
    await send(again, 'two')
    const sentAfter = { request: requestSystem(again), surface: surfaceSystem(again) }
    await again.ctx.fiber.dispose()

    // Applied, not sent, file kept.
    writeFileSync(join(cwd, 'kept.md'), 'Pending, kept.\n')
    const p = await boot('sps-pending-kept', [done()], { cwd })
    await p.slots('slots.apply', o([{ kind: 'file', path: 'kept.md' }]))
    const pendingLog = structuredClone(events(p))
    await p.ctx.fiber.dispose()
    const p2 = await boot('sps-pending-kept', [done()], { cwd, seed: pendingLog })
    const keptGet = await p2.slots('slots.get')
    await send(p2, 'go')
    const kept = { get: keptGet, request: requestSystem(p2), surface: surfaceSystem(p2) }
    await p2.ctx.fiber.dispose()

    // Sent once, then applied again and changed before it was sent.
    writeFileSync(join(cwd, 'moving.md'), 'First, sent.\n')
    const q = await boot('sps-pending-changed', [done()], { cwd })
    await q.slots('slots.apply', o([{ kind: 'file', path: 'moving.md' }]))
    await send(q, 'one')
    const firstSent = requestSystem(q)
    writeFileSync(join(cwd, 'moving.md'), 'Second, applied only.\n')
    await q.slots('slots.apply', o([{ kind: 'file', path: 'moving.md' }]))
    const changedLog = structuredClone(events(q))
    await q.ctx.fiber.dispose()
    writeFileSync(join(cwd, 'moving.md'), 'Third, edited after the apply.\n')
    const q2 = await boot('sps-pending-changed', [done()], { cwd, seed: changedLog })
    const changedGet = await q2.slots('slots.get')
    await send(q2, 'two')
    const changed = { get: changedGet, firstSent, request: requestSystem(q2), surface: surfaceSystem(q2) }
    // Apply again recovers.
    await q2.slots('slots.apply', o([{ kind: 'file', path: 'moving.md' }]))
    const recovered = await q2.slots('slots.get')
    await q2.ctx.fiber.dispose()
    return { sent, shown, sentAfter, kept, changed, recovered, systemPrompt: SYSTEM_PROMPT, header1: header(1, 'kept.md') }
  },

  async fork() {
    const cwd = project()
    writeFileSync(join(cwd, 'role.md'), 'Source version.\n')
    const h = await boot('sps-fork-source', [done()], { cwd, slots: o([{ kind: 'text', text: 'preset, ignored by forks' }]) })
    await h.slots('slots.apply', o([{ kind: 'file', path: 'role.md' }, { kind: 'text', text: 'Be terse.' }]))
    await send(h, 'one')
    const sent = requestSystem(h)
    const list = structuredClone(events(h))
    await h.ctx.fiber.dispose()
    writeFileSync(join(cwd, 'role.md'), 'Edited after the fork point.\n')
    const seed = buildForkSeed(list, list.at(-1).seq)
    const child = await boot('sps-fork-child', [done()], { cwd, seed, slots: o([{ kind: 'text', text: 'preset, ignored by forks' }]) })
    const shown = await child.slots('slots.get')
    await send(child, 'two')
    const result = { sent, shown, request: requestSystem(child), surface: surfaceSystem(child) }
    await child.ctx.fiber.dispose()
    return result
  },

  async preset() {
    const cwd = project()
    writeFileSync(join(cwd, 'preset.md'), 'From the preset.\n')
    const h = await boot('sps-preset', [done()], { cwd, slots: o([{ kind: 'file', path: 'preset.md' }, { kind: 'text', text: 'Preset text.' }]) })
    const before = await h.slots('slots.get')
    await send(h, 'hello')
    const withSlots = { before, request: requestSystem(h) }
    await h.ctx.fiber.dispose()
    const m = await boot('sps-preset-missing', [done()], { cwd, slots: o([{ kind: 'file', path: 'gone.md' }]) })
    const missingGet = await m.slots('slots.get')
    await send(m, 'hello')
    const missing = { get: missingGet, request: requestSystem(m), turnEnds: events(m).filter(event => event.type === 'turn/end').map(event => event.data.reason.kind) }
    await m.ctx.fiber.dispose()
    const d = await boot('sps-preset-default', [done()], { cwd })
    const plain = await d.slots('slots.get')
    await d.ctx.fiber.dispose()
    return {
      withSlots, missing, plain,
      expected: SYSTEM_PROMPT + header(1, 'preset.md') + 'From the preset.\n' + header(2, 'text') + 'Preset text.\n',
      systemPrompt: SYSTEM_PROMPT,
    }
  },

  async swap() {
    // Turn 1 builds measured cycles; the apply comes between the turns; turn 2
    // climbs over the high watermark (6,000 of 10,000) so the next step swaps
    // down to the low one (3,000), keeping one recent cycle.
    const cwd = project()
    const turn1 = [say(2000), say(2600), say(3200), done(3800)]
    const turn2 = [say(4600), say(5400), say(6400), say(3000), done(3200)]
    const h = await boot('sps-swap', [...turn1, ...turn2], { cwd })
    await h.rpc.manage({ v: 2, method: 'setSwapSettings', settings: { v: 2, highPercent: 60, lowPercent: 30, keepCycles: 1 } })
    await send(h, 'first task')
    await settle()
    await h.slots('slots.apply', o([{ kind: 'text', text: 'Applied mid-session.' }]))
    const applySeq = events(h).at(-1).seq
    await send(h, 'second task')
    await settle()
    const list = events(h)
    const ledger = foldLedger(list)
    const prunes = list.filter(event => event.type === 'compaction/prune').map(event => event.data.shadowedSeqs)
    const result = {
      applySeq,
      replaceSeq: list.find(event => event.type === 'system/message' && event.seq > applySeq)?.seq ?? null,
      prunes,
      cycles: ledger.cycles.map(cycle => ({ index: cycle.index, first: cycle.seqs[0] ?? null, state: cycle.state, swapped: cycle.swapped, fixed: cycle.holdsFixedNode })),
      surface: surfaceSystem(h),
      turnEnds: list.filter(event => event.type === 'turn/end').map(event => event.data.reason.kind),
      lastRequestSystem: requestSystem(h),
    }
    await h.ctx.fiber.dispose()
    return result
  },
}

const [name, route] = scenario.split(':')
let result
try {
  result = await scenarios[name](route)
} finally {
  for (const dir of made) rmSync(dir, { recursive: true, force: true })
}
// Flushed before exiting: the result is longer than one pipe buffer.
process.stdout.write(`${JSON.stringify(result)}\n`, () => process.exit(0))
