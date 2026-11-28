// @ts-nocheck -- run by tsx inside a temp dir whose node_modules symlink the target
// DSH packages (f1_env.py builds it per run); the bare imports below do not resolve
// in this repository tree, so this helper is deliberately outside any tsc project.
/**
 * F5 target-DSH harness: the real watt-code preset and host plugins on the
 * target's packages, driven by its MockAdapter with scripted usage. The model
 * window is 10,000 tokens; every plain reply is steered, so one cycle is an
 * assistant reply plus the steer message. Scenarios:
 *
 *   swap       base probe facts, a back swap in turn 1, a merging front swap in
 *              turn 2, the log-rebuild comparison with its two negative controls,
 *              and the same turn 2 after a restart from the log
 *   probe      a failing, a usage-less and a hanging base probe; a restart
 *              without a probe record
 *   stuck      nothing can be swapped: the fixed error, then recovery
 *   settings   the management RPC: set, refuse, take effect, survive a restart,
 *              a damaged record
 *   model      a model switch in both directions: the next step plans with the
 *              newly selected model's window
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
import { brandString } from '@deepseek-ai/dsh-brand'
import { createHash } from 'node:crypto'
import { mkdtempSync, readdirSync, readFileSync, rmSync, statSync } from 'node:fs'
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
const { BASE_PROBE_EVENT, BASE_PROBE_INSTRUCTION } = await import(pathToFileURL(join(dist, 'swap-base-probe.js')).href)
const { SWAP_SOURCE_KIND, SWAP_STUCK_MESSAGE } = await import(pathToFileURL(join(dist, 'swap.js')).href)

const WINDOW = 10000
/** The window of the model named `big`. */
const BIG_WINDOW = 100000
const textOf = message => (message.content ?? []).map(block => block.type === 'text' ? block.text : `<${block.type}>`).join('')
const isProbe = options => options.messages.some(message => message.role === 'user' && textOf(message) === BASE_PROBE_INSTRUCTION)
const shape = messages => messages.map(message => `${message.role}:${textOf(message).startsWith('[context swapped out') ? textOf(message) : textOf(message).slice(0, 24)}`)

/** A plain reply with a scripted input usage. */
const say = (input, text = 'thinking') => [
  { type: 'block-start', index: 0, blockType: 'text' },
  { type: 'text-delta', index: 0, text },
  { type: 'block-end', index: 0, block: { type: 'text', text } },
  { type: 'usage', usage: { inputTokens: Math.floor(input / 4), cacheReadTokens: input - Math.floor(input / 4), outputTokens: 5 } },
  { type: 'finish', reason: { kind: 'stop' } },
]
/** A `complete` call with a scripted input usage. */
const done = (input, id) => toolCallResponse(id, 'complete', { content: 'done' }).map(chunk => chunk.type === 'usage' ? { type: 'usage', usage: { inputTokens: input, outputTokens: 5 } } : chunk)

class ScriptedAdapter extends MockAdapter {
  probes = []
  normal = []
  /** ok | throw | no-usage | hang */
  probeMode = 'ok'
  /** Called with each normal request before it is answered. */
  onRequest = undefined
  constructor(replies) { super(replies) }
  override async resolveModel(provider, model) { return { ...await super.resolveModel(provider, model), context: { contextWindow: model === 'big' ? BIG_WINDOW : WINDOW } } }
  override async * stream(options) {
    if (!isProbe(options)) {
      this.normal.push(options)
      this.onRequest?.(options)
      yield* super.stream(options)
      return
    }
    this.probes.push(options)
    if (this.probeMode === 'throw') throw new Error('probe transport failed')
    if (this.probeMode === 'hang') {
      await new Promise((_resolve, reject) => { options.signal?.addEventListener('abort', () => { reject(new Error('aborted')) }, { once: true }) })
      return
    }
    if (this.probeMode !== 'no-usage') yield { type: 'usage', usage: { inputTokens: 200, cacheReadTokens: 800, outputTokens: 1 } }
    yield { type: 'finish', reason: { kind: 'stop' } }
  }
}

async function boot(sessionId, replies, seed, model = 'mock') {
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
  ctx.llm.registerAdapter(['mock'], adapter)
  await ctx.plugin({
    inject: ['agentPresets'],
    async* apply(child) {
      yield await child.agentPresets.register({ id: 'watt-code', plugins: [{ id: 'f5-agent', name: artifact, config: { python, oldHome } }] })
    },
  })
  const handle = await ctx.agents.create({
    sessionId: brandString(sessionId),
    agentOptions: { provider: 'mock', model },
    // F5 compares whole requests and runs no code: a child session keeps it
    // without a runtime and its selection notice (runtime-auto-create R1).
    meta: { cwd: temp('f5-cwd-'), parentSession: brandString('f5-parent') },
    ...seed === undefined ? {} : { seed },
    setup: async (agentCtx) => { await ctx.agentPresets.mount(agentCtx, 'watt-code') },
  })
  return { ctx, adapter, agent: handle.agent, session: handle.agent.session, rpc: ctx.wattCodeRuntimeRpc }
}

async function send(h, text) {
  const idle = h.agent.whenIdle()
  h.agent.followup(createUserMessage({ content: [{ type: 'text', text }], source: { kind: 'user' } }))
  await idle
}
const settle = (ms = 300) => new Promise(resolve => setTimeout(resolve, ms))
const set = (h, highPercent, lowPercent, keepCycles) => h.rpc.manage({ v: 2, method: 'setSwapSettings', settings: { v: 2, highPercent, lowPercent, keepCycles } })
const events = h => h.session.snapshotEvents()
const probeRecords = h => events(h).filter(event => event.type === BASE_PROBE_EVENT).map(event => ({ ...event.data, latencyMs: typeof event.data.latencyMs, ignorable: event.ignorable === true }))
const prunes = h => events(h).filter(event => event.type === 'compaction/prune').map(event => event.data)
const ledgerOf = list => foldLedger(list).cycles.map(cycle => [cycle.index, cycle.state, cycle.tokens, cycle.swapped])
const turnEnds = h => events(h).filter(event => event.type === 'turn/end').map(event => event.data.reason)
const hash = value => createHash('sha256').update(JSON.stringify(value)).digest('hex')
function storageState() {
  const root = join(home, 'storage')
  const walk = dir => readdirSync(dir).flatMap((name) => { const path = join(dir, name); return statSync(path).isDirectory() ? walk(path) : [[path.slice(root.length), hash(readFileSync(path, 'utf8'))]] })
  return JSON.stringify(walk(root).sort())
}

const scenarios = {
  async swap() {
    // Turn 1: inputs 2,000 / 3,500 / 5,000 / 6,500, then a swap, then 6,200. Turn 2: 3,000.
    const turn1 = [say(2000), say(3500), say(5000), say(6500), done(6200, 'c1')]
    const h = await boot('f5-swap', [...turn1, done(3000, 'c2')])
    await set(h, 60, 30, 1)
    const atRequest = []
    h.adapter.onRequest = (options) => { atRequest.push({ snapshot: structuredClone(events(h)), messages: structuredClone(options.messages) }) }
    await send(h, 'first task')
    await settle()
    const afterTurn1 = structuredClone(events(h))
    const first = h.adapter.normal[0]
    const probe = h.adapter.probes[0]
    const swapRequest = atRequest[4]
    // Rebuild the request after the swap from the log alone.
    const rebuilt = h.ctx.sessions.create(brandString('f5-swap-rebuilt'), { seed: swapRequest.snapshot }).deriveMessages()
    const swapSeqs = new Set(swapRequest.snapshot.filter((event, index, all) => event.type === 'compaction/prune' || (event.type === 'user/message' && event.data.source.kind === SWAP_SOURCE_KIND && all[index - 1]?.type === 'compaction/prune')).map(event => event.seq))
    // Negative control 1: the log as it was before the swap (the swap events never written).
    const preSwapLog = swapRequest.snapshot.slice(0, Math.min(...swapSeqs))
    const withoutSwap = h.ctx.sessions.create(brandString('f5-swap-unswapped'), { seed: preSwapLog }).deriveMessages()
    const shadowed = prunes(h)[0].shadowedSeqs
    const originalsBefore = hash(shadowed.map(seq => atRequest[3].snapshot[seq]))
    const originalsAfter = hash(shadowed.map(seq => afterTurn1[seq]))
    await send(h, 'second task')
    await settle()
    const liveTurn2 = h.adapter.normal.at(-1)
    const liveLedger = ledgerOf(events(h))
    const result = {
      probes: h.adapter.probes.length,
      probeMaxTokens: probe?.maxTokens,
      probeMessages: probe === undefined ? null : shape(probe.messages),
      probeSystemSame: JSON.stringify(probe?.messages[0]?.content) === JSON.stringify(first.messages[0].content),
      probeToolsSame: JSON.stringify(probe?.tools) === JSON.stringify(first.tools) && (first.tools ?? []).length === 4,
      probeHasSessionId: probe?.sessionId !== undefined,
      instructionInNormalRequests: h.adapter.normal.some(request => JSON.stringify(request.messages).includes(BASE_PROBE_INSTRUCTION)),
      probeRecords: probeRecords(h),
      requests: h.adapter.normal.map(request => shape(request.messages)),
      prunes: prunes(h),
      summaries: events(h).filter(event => event.type === 'user/message' && event.data.source.kind === SWAP_SOURCE_KIND).map(event => event.data.source.summary),
      ledgerAfterTurn1: ledgerOf(afterTurn1),
      ledger: liveLedger,
      rebuiltEqualsLive: JSON.stringify(rebuilt) === JSON.stringify(swapRequest.messages),
      controlWithoutSwapDetected: JSON.stringify(withoutSwap) !== JSON.stringify(swapRequest.messages),
      controlInMemoryDropDetected: JSON.stringify(rebuilt) !== JSON.stringify(swapRequest.messages.slice(0, -1)),
      originalsUnchanged: originalsBefore === originalsAfter,
      placeholdersOnSurface: [...h.session.surface.nodes].filter(seq => events(h)[seq].type === 'user/message' && events(h)[seq].data.source.kind === SWAP_SOURCE_KIND).length,
      turnEnds: turnEnds(h),
    }
    await h.ctx.fiber.dispose()
    // Restart: a new process state over the log as it was after turn 1; the same turn 2.
    const restarted = await boot('f5-swap', [done(3000, 'c2')], afterTurn1)
    await set(restarted, 60, 30, 1)
    await send(restarted, 'second task')
    await settle()
    Object.assign(result, {
      restartRequestEqual: JSON.stringify(shape(restarted.adapter.normal.at(-1).messages)) === JSON.stringify(shape(liveTurn2.messages)),
      restartLedgerEqual: JSON.stringify(ledgerOf(events(restarted))) === JSON.stringify(liveLedger),
      restartProbes: restarted.adapter.probes.length,
      restartProbeRecords: probeRecords(restarted).length,
    })
    await restarted.ctx.fiber.dispose()
    return result
  },

  async probe() {
    const result = {}
    for (const mode of ['throw', 'no-usage', 'hang']) {
      const h = await boot(`f5-probe-${mode}`, [done(2000, 'c1'), done(2500, 'c2')])
      h.adapter.probeMode = mode
      await send(h, 'first')
      await settle()
      // While the probe hangs, the log has a first reply and no probe record: what a restart would find.
      const withoutRecord = mode === 'hang' ? structuredClone(events(h)) : undefined
      if (mode === 'hang') await settle(10500)
      await send(h, 'second')
      await settle()
      result[mode] = { probes: h.adapter.probes.length, records: probeRecords(h), normalRequests: h.adapter.normal.length, turnEnds: turnEnds(h).map(reason => reason.kind), cycleZero: ledgerOf(events(h))[0] }
      await h.ctx.fiber.dispose()
      if (withoutRecord !== undefined) {
        // A restart after the first reply with no probe record in the log: failed, not resent.
        const lost = await boot('f5-probe-lost', [done(3000, 'c3')], withoutRecord)
        await send(lost, 'third')
        await settle()
        result.lost = { seedHadRecord: withoutRecord.some(event => event.type === BASE_PROBE_EVENT), probes: lost.adapter.probes.length, records: probeRecords(lost), normalRequests: lost.adapter.normal.length }
        await lost.ctx.fiber.dispose()
      }
    }
    return result
  },

  async stuck() {
    // Everything recent is kept (keepCycles 1000) and the human message's cycle is protected.
    const h = await boot('f5-stuck', [say(2000), say(6500), done(3000, 'c1')])
    await set(h, 60, 30, 1000)
    await send(h, 'first task')
    await settle()
    const stuckLog = structuredClone(events(h))
    const storage = storageState()
    const lastTurnEnd = stuckLog.findLast(event => event.type === 'turn/end')
    const result = {
      normalRequests: h.adapter.normal.length,
      reason: lastTurnEnd.data.reason,
      exact: lastTurnEnd.data.reason.error?.message === SWAP_STUCK_MESSAGE,
      surfaceEventsAfterLastReply: stuckLog.slice(stuckLog.findLastIndex(event => event.type === 'assistant/message') + 1).filter(event => event.surfaceOp !== undefined && event.data.source?.kind !== 'watt-code-steer').map(event => event.type),
      swapEvents: stuckLog.filter(event => event.type === 'compaction/prune').length,
      status: h.agent.status,
    }
    // A new human message makes the old content movable.
    await send(h, 'second task')
    await settle()
    Object.assign(result, {
      storageUnchangedWhenStuck: storage === storageState(),
      normalRequestsAfter: h.adapter.normal.length,
      recoveredRequest: shape(h.adapter.normal.at(-1).messages),
      prunesAfter: prunes(h).length,
      turnEnds: turnEnds(h).map(reason => reason.kind),
    })
    await h.ctx.fiber.dispose()
    return result
  },

  async settings() {
    const h = await boot('f5-settings', [say(1000), say(1100), say(1200), say(1300), done(900, 'c1')])
    const result = {}
    result.defaults = await h.rpc.manage({ v: 2, method: 'getSwapSettings', sessionId: null })
    result.refused = []
    for (const settings of [
      { v: 2, highPercent: 100, lowPercent: 20, keepCycles: 5 },
      { v: 2, highPercent: 20, lowPercent: 20, keepCycles: 5 },
      { v: 2, highPercent: 60, lowPercent: 20, keepCycles: 2.5 },
      { v: 2, highPercent: 60, lowPercent: 20, keepCycles: 0 },
      { v: 2, highPercent: 60, lowPercent: 20, keepCycles: 1001 },
      { v: 3, highPercent: 60, lowPercent: 20, keepCycles: 5 },
      // The previous format (messages kept) is refused, never read as cycles.
      { v: 1, highPercent: 60, lowPercent: 20, keepRecent: 10 },
      { v: 1, highPercent: 60, lowPercent: 20, keepCycles: 5 },
    ]) result.refused.push(await h.rpc.manage({ v: 2, method: 'setSwapSettings', settings }))
    result.badSession = await h.rpc.manage({ v: 2, method: 'getSwapSettings', sessionId: 7 })
    result.set = await set(h, 12.5, 5, 2)
    // 12.5% of 10,000 = 1,250: the 1,300 reply triggers. keepCycles 2 keeps cycles 3 and 4; cycles 1 and 2 (100 each) move.
    await send(h, 'task')
    await settle()
    result.withSession = await h.rpc.manage({ v: 2, method: 'getSwapSettings', sessionId: 'f5-settings' })
    result.unknownSession = await h.rpc.manage({ v: 2, method: 'getSwapSettings', sessionId: 'nope' })
    result.prunes = prunes(h)
    result.requests = h.adapter.normal.map(request => shape(request.messages))
    await h.ctx.fiber.dispose()
    const second = await boot('f5-settings-2', [])
    result.afterRestart = await second.rpc.manage({ v: 2, method: 'getSwapSettings', sessionId: null })
    // A record in the previous format: refused like any damaged record, not migrated.
    await second.ctx.wattCodeRuntime.swap.domain.global.set({ v: 1, highPercent: 60, lowPercent: 20, keepRecent: 10 })
    result.damaged = await second.rpc.manage({ v: 2, method: 'getSwapSettings', sessionId: null })
    result.damagedServiceRead = second.ctx.wattCodeRuntime.swapSettings()
    result.repaired = await set(second, 60, 20, 5)
    result.afterRepair = await second.rpc.manage({ v: 2, method: 'getSwapSettings', sessionId: null })
    await second.ctx.fiber.dispose()
    return result
  },
}

scenarios.model = async function () {
  // Turn 1 ends at 6,500 of input. 60% is 6,000 on the 10,000 window and 60,000 on the 100,000 one.
  const turn1 = () => [say(2000), say(3500), say(5000), done(6500, 'c1')]
  const result = {}
  for (const [name, from, to] of [['toBigger', 'mock', 'big'], ['toSmaller', 'big', 'mock']]) {
    const h = await boot(`f5-model-${name}`, [...turn1(), done(6600, 'c2')], undefined, from)
    await set(h, 60, 30, 1)
    await send(h, 'first task')
    await settle()
    const prunesBefore = prunes(h).length
    await h.agent.model.select({ provider: 'mock', model: to })
    await send(h, 'second task')
    await settle()
    result[name] = {
      prunesBefore,
      prunes: prunes(h),
      request: shape(h.adapter.normal.at(-1).messages),
      requestModel: h.adapter.normal.at(-1).model,
      loggedWindows: events(h).filter(event => event.type === 'request/context').map(event => event.data.contextWindow),
      turnEnds: turnEnds(h).map(reason => reason.kind),
    }
    await h.ctx.fiber.dispose()
  }
  return result
}

const run = scenarios[scenario]
if (run === undefined) throw new Error(`unknown scenario ${scenario}`)
let out
try {
  out = await run()
} finally {
  for (const dir of made) rmSync(dir, { recursive: true, force: true })
}
process.stdout.write(`${JSON.stringify(out)}\n`)
process.exit(0)
