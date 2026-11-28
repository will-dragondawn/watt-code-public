// @ts-nocheck -- run under tsx from a temp dir whose node_modules symlink the
// target DSH packages (f15_env.py builds it per run); bare imports do not
// resolve in this repository tree.
/**
 * F1.5 target-DSH harness for the explicit-selection lifecycle.
 *
 * Boots the real storage/sandbox/typert services, the global runtime host and
 * the watt-code preset, drives agents with the target's MockAdapter, and prints one
 * JSON object with the observed facts.
 */

import { Context } from '@deepseek-ai/cordis'
import Loader from '@deepseek-ai/cordis-plugin-loader'
import Group from '@deepseek-ai/cordis-plugin-group'
import LlmRuntime, { createUserMessage, type GenerateOptions } from '@deepseek-ai/dsh-llm'
import SessionStore, { type SessionId } from '@deepseek-ai/dsh-session'
import SessionProjectionRegistry from '@deepseek-ai/dsh-session-projection'
import SystemPrompt from '@deepseek-ai/dsh-system-prompt'
import ToolRuntime from '@deepseek-ai/dsh-tools'
import * as NativeToolExecutor from '@deepseek-ai/dsh-tool-executor-native'
import AgentRegistry, { type Agent } from '@deepseek-ai/dsh-agent'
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
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
import { homedir, tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { spawnSync } from 'node:child_process'
import { pathToFileURL } from 'node:url'

const scenario = process.argv[2] ?? 'ac1-restart'
/** Directories the scenario makes; removed when it ends, pass or fail. */
const made: string[] = []
const temp = (prefix: string, base = tmpdir()) => { const dir = mkdtempSync(join(base, prefix)); made.push(dir); return dir }
const target = process.env.WATT_CODE_TARGET_DSH
const hostArtifact = process.env.F15_HOST
const presetArtifact = process.env.F15_PRESET
const python = process.env.F15_PYTHON
const oldHome = process.env.F15_OLD_HOME
const home = process.env.F15_HOME
const cwd = process.env.F15_CWD
if (!target || !hostArtifact || !presetArtifact || !python || !oldHome || !home || !cwd) {
  throw new Error('f15 helper: WATT_CODE_TARGET_DSH, F15_HOST, F15_PRESET, F15_PYTHON, F15_OLD_HOME, F15_HOME, F15_CWD are required')
}
process.env.DSH_HOME = home

const mock = await import(pathToFileURL(join(target, 'packages/core/agent-loop/tests/mock-adapter.ts')).href) as {
  MockAdapter: new (script: unknown[]) => { requests: GenerateOptions[] }
  textResponse: (text: string) => unknown
  toolCallResponse: (rawCallId: string, name: string, args: object) => unknown
}
const { MockAdapter, toolCallResponse, textResponse } = mock

/**
 * Every session now sends one base probe (F5). It is answered here, outside the
 * script and outside `requests`, so both stay the conversation's own.
 */
class ConversationAdapter extends MockAdapter {
  async * stream(options: GenerateOptions): AsyncIterable<unknown> {
    const probe = options.messages.some(message => message.role === 'user'
      && (message.content as { text?: string }[])[0]?.text === 'Reply with the single token ACK and nothing else.')
    if (!probe) {
      yield* (MockAdapter.prototype as unknown as { stream(options: GenerateOptions): AsyncIterable<unknown> }).stream.call(this, options)
      return
    }
    yield { type: 'usage', usage: { inputTokens: 1, outputTokens: 1 } }
    yield { type: 'finish', reason: { kind: 'stop' } }
  }
}

interface RuntimeServiceLike {
  create(sessionId: string): Promise<Summary>
  select(sessionId: string, runtimeId: string, expectedCurrent: string | null, discardConfirmed: boolean): Promise<void>
  stop(runtimeId: string): Promise<void>
  execute(sessionId: string, code: string, signal: AbortSignal, showMaxBytes: number): Promise<Cell>
  list(): Promise<Summary[]>
  logs(query: unknown): Promise<{ records: { text: string, executionId: string | null, kind: string }[] }>
  pendingNotices(sessionId: string): { id: string, reason: string, v: number }[]
  boundRuntime(sessionId: string): string | undefined
  ensureSession(sessionId: string, cwd: string): void
  awaitAutoPrepare(sessionId: string): Promise<void>
}

interface Summary {
  id: string
  cwd: string
  sessionId: string | null
  state: 'new' | 'in-use' | 'dead'
  availability: 'idle' | 'busy' | 'unreachable' | null
  activeExecutionId: string | null
}

interface Cell { outputs: { text: string }[], outcome: { kind: string } }

interface Harness {
  ctx: Context
  adapter: InstanceType<typeof MockAdapter>
  agent: Agent
  sessionId: string
  runtime: RuntimeServiceLike
}

async function boot(sessionId: string, script: unknown[], sessionCwd: string = cwd!, options: { agent?: boolean, limits?: false, parent?: string, storedHeaders?: { id: string, cwd: string }[] } = {}): Promise<Harness> {
  const ctx = new Context()
  ctx.baseUrl = pathToFileURL(join(target!, 'packages/bundle/web-app/')).href
  await ctx.plugin(Loader)
  ctx.loader.builtins.group = Group
  await ctx.plugin(LlmRuntime)
  await ctx.plugin(SessionStore)
  if (options.persistence) {
    const storage = await import('@deepseek-ai/dsh-session-persistence-jsonl')
    await ctx.plugin(storage, { root: temp('wait-visible-persistence-') })
  }
  await ctx.plugin(SessionProjectionRegistry)
  await ctx.plugin(SystemPrompt, { personaPrefix: '' })
  await ctx.plugin(ToolRuntime)
  await ctx.plugin(NativeToolExecutor)
  await ctx.plugin(AgentRegistry)
  await ctx.plugin(AgentLoop, { agents: [] })
  await ctx.plugin(SubprocessLocal)
  await ctx.plugin(Storage)
  await ctx.plugin(StorageJson as never, { root: join(home!, 'storage') })
  await ctx.plugin(StorageDomain as never, { backend: 'json' })
  await ctx.plugin(SandboxLocal, {})
  // The host reads each session's mode from sandboxPolicy (runtime-permissions R1). A stand-in:
  // every session is workspace-write, and requests carry no policy context.
  ;(ctx as unknown as { provide(name: string, value: unknown): void }).provide('sandboxPolicy', { resolve: () => ({ mode: 'workspace-write' }) })
  // service-relay: the host keeps registered header values in the DSH credential store.
  await ctx.plugin(CredentialsLocal, { watch: false })
  await ctx.plugin(TypertRegistry)
  const host = await import(pathToFileURL(hostArtifact!).href) as { apply: unknown, inject: string[] }
  await ctx.plugin({ name: 'watt-code-runtime-host', inject: host.inject, apply: host.apply }, { python, oldHome })
  await ctx.plugin(AgentPresets, { default: 'watt-code' })
  const adapter = new ConversationAdapter(script)
  ctx.llm.registerAdapter(['mock'], adapter)
  await ctx.plugin({
    inject: ['agentPresets'],
    async* apply(child: Context) {
      yield await child.agentPresets.register({
        id: 'watt-code',
        plugins: [{ id: 'watt-preset', name: presetArtifact, config: { oldHome } }],
      })
    },
  })
  const createAgent = async (): Promise<Agent> => (await ctx.agents.create({
    sessionId: brandString<SessionId>(sessionId),
    agentOptions: { provider: 'mock', model: 'mock' },
    // A child session is left to explicit selection (runtime-auto-create R1).
    meta: { cwd: sessionCwd, ...options.parent === undefined ? {} : { parentSession: brandString<SessionId>(options.parent) } },
    setup: async (agentCtx: Context) => { await ctx.agentPresets.mount(agentCtx, 'watt-code') },
  })).agent
  const runtime = (ctx as unknown as { wattCodeRuntime: RuntimeServiceLike }).wattCodeRuntime
  // Earlier features' expectations assume the old fixed 2048-byte limits;
  // F3 scenarios set their own through setLimits.
  if (options.limits !== false) await setLimits(runtime, { v: 1, showMaxBytes: 2048, resultMaxBytes: 2048 })
  if (options.agent === false) {
    // Like DSH after a restart: no live agent until something resumes the session.
    // A stand-in for DSH's sessionController resumes it on demand, counting calls.
    const harness = { ctx, adapter, agent: undefined as unknown as Agent, sessionId, runtime, resumes: 0 }
    // This harness keeps sessions in memory, so a stored header exists only when
    // a scenario says so; the shape is DSH's list() snapshot.
    if (options.storedHeaders !== undefined) {
      const headers = options.storedHeaders
      ;(ctx as unknown as { provide(name: string, value: unknown): void }).provide('sessionPersistence', {
        async list() { return headers.map(header => ({ header: { id: header.id, cwd: header.cwd } })) },
        // A stored session's log: the host reads the last recorded permission from it.
        async open(id: string) {
          if (options.unreadableLog === true) throw new Error('the log cannot be read')
          return {
            async read() { return { events: options.storedEvents?.[id] ?? [] } },
            async close() {},
          }
        },
      })
    }
    let pending: Promise<Agent> | undefined
    ;(ctx as unknown as { provide(name: string, value: unknown): void }).provide('sessionController', {
      async resolveAgent(id: string) {
        if (id !== sessionId) return { error: new Error('unknown session') }
        harness.resumes += 1
        pending ??= createAgent().then((agent) => { harness.agent = agent; return agent })
        return { agent: await pending }
      },
    })
    return harness
  }
  // DSH's session controller (the host subscribes to job ends once it exists); this stand-in returns live agents.
  ;(ctx as unknown as { provide(name: string, value: unknown): void }).provide('sessionController', {
    async resolveAgent(id: string) {
      const live = (ctx as unknown as { agents: { get(id: string): Agent | undefined } }).agents.get(id)
      return live === undefined ? { error: new Error('unknown session') } : { agent: live }
    },
  })
  const agent = await createAgent()
  // runtime-auto-create: a new session gets a runtime created and selected; let it settle.
  await runtime.awaitAutoPrepare(sessionId)
  return { ctx, adapter, agent, sessionId, runtime }
}

/** The management RPC's limits methods, reached through the service's private store. */
interface LimitsStoreLike {
  read(): { limits: unknown, error: string | null }
  set(limits: unknown): Promise<unknown>
}

function limitsStore(runtime: RuntimeServiceLike): LimitsStoreLike {
  return (runtime as unknown as { limits: LimitsStoreLike }).limits
}

/** The management RPC endpoint, as the panel and headless batches call it. */
function managementRpc(h: Harness): { manage(request: unknown): Promise<{ ok: boolean, value?: unknown, code?: string, message?: string }> } {
  return (h.ctx as unknown as { wattCodeRuntimeRpc: ReturnType<typeof managementRpc> }).wattCodeRuntimeRpc
}

async function setLimits(runtime: RuntimeServiceLike, limits: unknown): Promise<void> {
  await limitsStore(runtime).set(limits)
}

async function send(h: Harness, text: string): Promise<void> {
  const idle = h.agent.whenIdle()
  h.agent.followup(createUserMessage({ content: [{ type: 'text', text }], source: { kind: 'user' } }))
  await idle
}

function messages(request: GenerateOptions | undefined): unknown[] {
  return request === undefined ? [] : request.messages
}

function toolResults(request: GenerateOptions | undefined): string[] {
  const list = messages(request) as { role?: string, content?: { type?: string, text?: string }[] }[]
  return list.filter(message => message.role === 'tool')
    .map(message => (message.content ?? []).flatMap(block => block.type === 'text' && typeof block.text === 'string' ? [block.text] : []).join(''))
}

function lastToolResult(request: GenerateOptions | undefined): string {
  return toolResults(request).at(-1) ?? ''
}

function noticeCount(request: GenerateOptions | undefined): number {
  return (JSON.stringify(messages(request)).match(/WATT_CODE_RUNTIME_NOTICE_V2/g) ?? []).length
}

function events(agent: Agent): string[] {
  return agent.session.snapshotEvents().map(event => event.type)
}

async function waitFor(condition: () => boolean, timeoutMs: number): Promise<void> {
  const deadline = Date.now() + timeoutMs
  while (!condition()) {
    if (Date.now() > deadline) throw new Error('waitFor timed out')
    await new Promise(resolve => setTimeout(resolve, 50))
  }
}

/** The fixed sentence of every runtime notice in a request, in order. */
function noticeTexts(request: GenerateOptions | undefined): string[] {
  const text = JSON.stringify(messages(request))
  return [...text.matchAll(/WATT_CODE_RUNTIME_NOTICE_V2\\n(?:[^"]|\\")*?\\n([^"\\]+)/g)].map(match => match[1].trim())
}

/** Logged job notice messages: id, source and text. */
function jobNoticeEvents(agent: Agent): { id: string, source: unknown, text: string }[] {
  return agent.session.snapshotEvents()
    .filter(event => event.type === 'user/message')
    .map(event => event.data as { id?: unknown, source?: unknown, content?: { text?: string }[] })
    .filter(data => typeof data.id === 'string' && data.id.startsWith('jn1_'))
    .map(data => ({ id: data.id as string, source: data.source, text: (data.content ?? []).map(block => block.text ?? '').join('') }))
}

async function dispose(h: Harness): Promise<void> {
  await h.ctx.fiber.dispose()
}

async function create(h: Harness): Promise<Summary> {
  return h.runtime.create(h.sessionId)
}

/** The runtime the host created and selected for the new session (runtime-auto-create). */
async function auto(h: Harness): Promise<Summary> {
  await h.runtime.awaitAutoPrepare(h.sessionId)
  const id = h.runtime.boundRuntime(h.sessionId)
  const found = (await h.runtime.list()).find(item => item.id === id)
  if (found === undefined) throw new Error(`no automatic runtime for ${h.sessionId}`)
  return found
}

async function select(h: Harness, id: string, expected: string | null, confirmed: boolean): Promise<void> {
  return h.runtime.select(h.sessionId, id, expected, confirmed)
}

function errorCode(error: unknown): string | undefined {
  return typeof error === 'object' && error !== null && 'code' in error ? String(error.code) : undefined
}

/** Kill a runtime's process group directly (the registry is the test's source of the pid). */
function crash(runtimeId: string): void {
  const registryPath = join(home!, 'storage', 'watt_code_runtime.json')
  const registry = JSON.parse(readFileSync(registryPath, 'utf8'))
  const processInfo = registry?.global?.runtimes?.[runtimeId]?.process
  if (!processInfo) throw new Error('no recorded process identity')
  process.kill(-Number(processInfo.pid), 'SIGKILL')
}

const scenarios: Record<string, () => Promise<unknown>> = {
  async 'ac1-restart'(): Promise<unknown> {
    const sessionId = `f15-ac1-${String(Date.now())}`
    const first = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'x = 42\nprint("not-model")\nshow_to_llm(x, size=16)' }),
      toolCallResponse('c2', 'execute_code', { code: '1/0' }),
      toolCallResponse('c3', 'complete', { content: 'ok' }),
    ])
    const runtime = await auto(first)
    await send(first, 'set and fail')
    const firstResult = lastToolResult(first.adapter.requests[1])
    const errorResult = lastToolResult(first.adapter.requests[2])
    await dispose(first)

    const resumed = await boot(sessionId, [
      toolCallResponse('c4', 'execute_code', { code: 'show_to_llm(x, size=16)' }),
      toolCallResponse('c5', 'complete', { content: 'ok' }),
    ])
    await send(resumed, 'resume')
    return {
      firstResult,
      errorResult,
      runtimeId: runtime.id,
      resumedRuntimeId: resumed.runtime.boundRuntime(sessionId),
      resumedResult: lastToolResult(resumed.adapter.requests[1]),
      list: await resumed.runtime.list(),
      pending: resumed.runtime.pendingNotices(sessionId),
      final: await dispose(resumed),
    }
  },

  async 'ac2-cancel'(): Promise<unknown> {
    const sessionId = `f15-ac2-${String(Date.now())}`
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'x = 7\nshow_to_llm(x, size=16)' }),
      toolCallResponse('c2', 'complete', { content: 'ok' }),
      toolCallResponse('c3', 'execute_code', { code: 'while True: pass' }),
      toolCallResponse('c4', 'execute_code', { code: 'try:\n    while True: pass\nexcept KeyboardInterrupt:\n    while True: pass' }),
    ])
    const runtime = await auto(h)
    await send(h, 'set')

    const cooperative = h.agent.whenIdle()
    h.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'cooperative' }], source: { kind: 'user' } }))
    await new Promise(resolve => setTimeout(resolve, 700))
    h.agent.cancel({ kind: 'user' })
    await cooperative
    const afterCooperative = await h.runtime.execute(sessionId, 'show_to_llm(x, size=16)', new AbortController().signal, 2048)

    const stubborn = h.agent.whenIdle()
    h.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'stubborn' }], source: { kind: 'user' } }))
    await new Promise(resolve => setTimeout(resolve, 900))
    h.agent.cancel({ kind: 'user' })
    await stubborn
    const stubbornStart = Date.now()
    const afterStubborn = await h.runtime.execute(sessionId, 'show_to_llm(x, size=16)', new AbortController().signal, 2048)
    const stubbornMs = Date.now() - stubbornStart

    await h.runtime.stop(runtime.id)
    await dispose(h)
    return { runtimeId: runtime.id, afterCooperative, afterStubborn, stubbornMs }
  },

  // runtime-quick-bind: binding a session nobody has opened since the host
  // started must work from its stored header, without resuming its agent.
  async 'rqb-cold-session'(): Promise<unknown> {
    // A stored session whose runtime is gone, exactly what a restart leaves
    // behind: the first boot writes the header, the second has no live agent.
    const sessionId = `rqb-cold-${String(Date.now())}`
    const first = await boot(sessionId, [])
    const prepared = await auto(first)
    await first.runtime.stop(prepared.id)
    await dispose(first)
    const h = await boot(sessionId, [], cwd, { agent: false, storedHeaders: [{ id: sessionId, cwd: cwd! }] }) as Harness & { resumes: number }
    const attempt = async (operation: () => Promise<unknown>): Promise<string> => {
      try { await operation(); return 'ok' } catch (error) { return error instanceof Error ? error.message : String(error) }
    }
    const created = await h.runtime.create(sessionId).catch(error => ({ error }))
    const createResult = 'error' in created ? String((created as { error: Error }).error.message) : 'ok'
    const runtimeId = 'error' in created ? undefined : (created as { id: string }).id
    const selectResult = runtimeId === undefined
      ? 'not attempted'
      : await attempt(() => h.runtime.select(sessionId, runtimeId, null, false))
    const bound = h.runtime.boundRuntime(sessionId) ?? null
    const resumes = h.resumes
    if (runtimeId !== undefined) await h.runtime.stop(runtimeId).catch(() => undefined)
    await dispose(h)
    return { createResult, selectResult, bound, resumes }
  },

  // runtime-quick-bind acceptance evidence: what the model actually reads around
  // bind / stop / failed retry / rebind / crash, the refusals a cold session earns,
  // and two sessions bound in one batch running in their own directories.
  // AC-3 "each row executes in its own directory": two sessions in different
  // directories, both bound, and each runtime reports its own cwd.
  async 'rqb-batch-cwd'(): Promise<unknown> {
    const { mkdtempSync, rmSync } = await import('node:fs')
    const { tmpdir } = await import('node:os')
    const { join: joinPath } = await import('node:path')
    const dirA = mkdtempSync(joinPath(tmpdir(), 'rqb-cwd-a-'))
    const dirB = mkdtempSync(joinPath(tmpdir(), 'rqb-cwd-b-'))
    const one = async (id: string, directory: string): Promise<unknown> => {
      const harness = await boot(id, [toolCallResponse('c1', 'execute_code', { code: 'import os\nshow_to_llm(os.getcwd(), size=256)' })], directory, { parent: 'rqb-parent' })
      const created = await harness.runtime.create(id)
      await harness.runtime.select(id, created.id, null, false)
      await send(harness, 'cwd')
      const seen = lastToolResult(harness.adapter.requests.at(-1)).trim()
      await dispose(harness)
      return { cwd: seen }
    }
    try {
      const first = await one(`rqb-cwd-a-${String(Date.now())}`, dirA)
      const second = await one(`rqb-cwd-b-${String(Date.now())}`, dirB)
      return { first, second, dirA, dirB }
    } finally {
      rmSync(dirA, { recursive: true, force: true })
      rmSync(dirB, { recursive: true, force: true })
    }
  },

  async 'rqb-accept'(): Promise<unknown> {
    const sessionId = `rqb-accept-${String(Date.now())}`
    let step = 'boot'
    try {
    const h = await boot(sessionId, [
      toolCallResponse('r1', 'complete', { content: 'ok' }),
      toolCallResponse('r2', 'complete', { content: 'ok' }),
      toolCallResponse('r3', 'complete', { content: 'ok' }),
      toolCallResponse('r4', 'complete', { content: 'ok' }),
      toolCallResponse('r5', 'complete', { content: 'ok' }),
      toolCallResponse('r6', 'complete', { content: 'ok' }),
      toolCallResponse('r7', 'complete', { content: 'ok' }),
    ], cwd, { parent: 'rqb-parent' })
    step = 'create-first'
    const first = await create(h)
    step = 'select-first'
    await select(h, first.id, null, false)
    await send(h, 'selected')
    const selected = noticeTexts(h.adapter.requests.at(-1))
    const selectedCount = noticeCount(h.adapter.requests.at(-1))

    // AC-6: an explicit stop tells the model nothing, and the rebind after it carries
    // the one reminder - the same request chain as the crash case.
    step = 'stop-then-rebind'
    await h.runtime.stop(first.id)
    await send(h, 'after stop')
    const afterStop = noticeTexts(h.adapter.requests.at(-1))
    const afterStopCount = noticeCount(h.adapter.requests.at(-1))
    const stoppedAgain = await create(h)
    await select(h, stoppedAgain.id, null, false)
    await send(h, 'rebound after stop')
    const afterStopRebind = noticeTexts(h.adapter.requests.at(-1))
    const afterStopRebindCount = noticeCount(h.adapter.requests.at(-1))

    step = 'failed-retry'
    // A retry that loses the CAS must not notify: select against a wrong current.
    let retryCode: string | undefined
    try { await select(h, stoppedAgain.id, 'rt1_00000000-0000-4000-8000-000000000000', false) } catch (error) { retryCode = errorCode(error) }
    await send(h, 'after failed retry')
    const afterRetry = noticeTexts(h.adapter.requests.at(-1))
    const afterRetryCount = noticeCount(h.adapter.requests.at(-1))

    // The runtime dies while the session is bound: the next send learns it.
    const manager = (h.runtime as unknown as { manager: { liveCount(): number } }).manager
    const registry = (manager as unknown as { store: { snapshot(): { runtimes: Record<string, { process: { pid: number } | null }>, bindings: Record<string, { runtimeId: string | null }> } } }).store.snapshot()
    const liveId = Object.entries(registry.bindings).find(([id]) => id === sessionId)?.[1]?.runtimeId ?? null
    const record = liveId === null ? undefined : registry.runtimes[liveId]
    if (record?.process !== null && record?.process !== undefined) {
      try { process.kill(record.process.pid, 'SIGKILL') } catch { /* already gone */ }
    }
    await new Promise(resolve => setTimeout(resolve, 1200))
    await send(h, 'after crash')
    const afterCrash = noticeTexts(h.adapter.requests.at(-1))
    const afterCrashCount = noticeCount(h.adapter.requests.at(-1))

    step = 'create-third'
    const third = await create(h)
    step = 'select-third'
    await select(h, third.id, null, false)
    await send(h, 'rebuilt after crash')
    const afterCrashRebind = noticeTexts(h.adapter.requests.at(-1))
    const afterCrashRebindCount = noticeCount(h.adapter.requests.at(-1))
    await dispose(h)

    // Refusals a cold session must earn: a read-only one, a log this host cannot
    // read, and an unrecognised value - none may start as the writable default.
    const refusal = async (id: string, storedEvents: Record<string, unknown[]>, readable = true, directory = '/nonexistent-rqb-directory'): Promise<string> => {
      const one = await boot(id, [], directory, {
        agent: false,
        storedHeaders: [{ id, cwd: directory }],
        storedEvents,
        ...(readable ? {} : { unreadableLog: true }),
      })
      const attempt = await one.runtime.create(id).catch(error => (error instanceof Error ? error.message : String(error)))
      await dispose(one)
      return typeof attempt === 'string' ? attempt : 'created'
    }
    const readonlyId = `rqb-ro-${String(Date.now())}`
    const readonlyCold = await refusal(readonlyId, { [readonlyId]: [{ type: 'sandbox/mode', data: { mode: 'read-only' } }] })
    const unreadableCold = await refusal(`rqb-unreadable-${String(Date.now())}`, {}, false)
    const valuelessId = `rqb-valueless-${String(Date.now())}`
    const valuelessCold = await refusal(valuelessId, { [valuelessId]: [{ type: 'sandbox/mode', data: {} }] })
    const noEventId = `rqb-noevent-${String(Date.now())}`
    // The control: no event at all takes the default and the runtime really starts.
    const noEventCold = await refusal(noEventId, {}, true, cwd)
    return { selected, selectedCount, afterStop, afterStopCount, afterStopRebind, afterStopRebindCount, afterRetry, afterRetryCount, retryCode, afterCrash, afterCrashCount, afterCrashRebind, afterCrashRebindCount, readonlyCold, unreadableCold, valuelessCold, noEventCold }
    } catch (error) {
      return { step, error: error instanceof Error ? error.message : String(error)}
    }
  },

  async 'ac3-selection'(): Promise<unknown> {
    const sessionId = `f15-ac3-${String(Date.now())}`
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'complete', { content: 'x' }),
      toolCallResponse('c2', 'execute_code', { code: 'v = 1\nshow_to_llm(v, size=16)' }),
      toolCallResponse('c3', 'complete', { content: 'ok' }),
      toolCallResponse('c4', 'complete', { content: 'ok' }),
      toolCallResponse('c5', 'complete', { content: 'ok' }),
    ], cwd, { parent: 'f15-parent' })
    // Sending without a selection is locked in the client (no host pre-step
    // fallback), so this scenario only sends once a runtime is selected.
    const first = await create(h)
    const afterCreate = { state: first.state, bound: h.runtime.boundRuntime(sessionId) }
    const afterCreateRequests = h.adapter.requests.length

    await select(h, first.id, null, false)
    await send(h, 'selected')
    const selectedNoticeCount = noticeCount(h.adapter.requests.at(-1))
    await send(h, 'acknowledge')
    const pendingAfterAck = h.runtime.pendingNotices(sessionId)
    const second = await create(h)
    let confirmCode: string | undefined
    try { await select(h, second.id, first.id, false) } catch (error) { confirmCode = errorCode(error) }
    const beforeSwitch = (await h.runtime.list()).find(item => item.id === first.id)
    await select(h, second.id, first.id, true)
    const afterSwitch = await h.runtime.list()
    let deadSelectCode: string | undefined
    try { await select(h, first.id, second.id, true) } catch (error) { deadSelectCode = errorCode(error) }
    await h.runtime.stop(second.id)
    const afterStop = { bound: h.runtime.boundRuntime(sessionId) ?? null, pending: h.runtime.pendingNotices(sessionId).map(notice => notice.reason) }
    return {
      sessionId,
      afterCreate,
      afterCreateRequests,
      selectedNoticeCount,
      pendingAfterAck,
      confirmCode,
      beforeSwitch,
      afterSwitch,
      deadSelectCode,
      afterStop,
      events: events(h.agent),
    }
  },

  async 'ac3-crash'(): Promise<unknown> {
    const sessionId = `f15-crash-${String(Date.now())}`
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'x = 9\nshow_to_llm(x, size=16)' }),
      toolCallResponse('c2', 'complete', { content: 'ok' }),
      toolCallResponse('c3', 'execute_code', { code: 'show_to_llm(x, size=16)' }),
      toolCallResponse('c4', 'complete', { content: 'ok' }),
    ])
    const runtime = await auto(h)
    await send(h, 'set')
    crash(runtime.id)
    // Observe only the cached selection: a runtime request here could mask a
    // failure to detect the dropped connection on its own.
    await waitFor(() => h.runtime.boundRuntime(sessionId) === undefined, 30000).catch((error: unknown) => {
      throw new Error(`crash of ${runtime.id} did not clear the selection without a runtime request`, { cause: error })
    })
    const afterCrash = {
      bound: h.runtime.boundRuntime(sessionId),
      pending: h.runtime.pendingNotices(sessionId).map(notice => notice.reason),
      list: await h.runtime.list(),
    }
    // A crashed runtime keeps the binding record: no automatic replacement.
    const replacement = await create(h)
    await select(h, replacement.id, null, false)
    const toolTexts = (): string[] => h.agent.session.snapshotEvents()
      .filter(event => event.type === 'tool/result')
      .flatMap(event => (event.data as { message?: { content?: { type: string, text?: string }[] } }).message?.content ?? [])
      .flatMap(block => block.type === 'text' && typeof block.text === 'string' ? [block.text] : [])
    const before = toolTexts().length
    await send(h, 'new runtime')
    const replacementResults = toolTexts().slice(before).join('\n')
    return {
      runtimeId: runtime.id,
      afterCrash,
      replacementResults,
      replacement: replacement.id,
      newIdentical: replacement.id === runtime.id,
      pendingEnd: h.runtime.pendingNotices(sessionId).map(notice => notice.reason),
    }
  },

  async 'ac3-resume'(): Promise<unknown> {
    const sessionId = `f15-resume-${String(Date.now())}`
    const first = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'r = 3\nshow_to_llm(r, size=16)' }),
      toolCallResponse('c2', 'complete', { content: 'ok' }),
    ])
    const runtime = await auto(first)
    await send(first, 'live')
    await dispose(first)

    const live = await boot(sessionId, [toolCallResponse('c3', 'complete', { content: 'ok' })])
    const liveState = { bound: live.runtime.boundRuntime(sessionId), list: await live.runtime.list() }
    await dispose(live)

    const deadSession = `f15-dead-${String(Date.now())}`
    const before = await boot(deadSession, [toolCallResponse('c4', 'complete', { content: 'ok' })])
    const doomed = await auto(before)
    await dispose(before)
    crash(doomed.id)
    await new Promise(resolve => setTimeout(resolve, 150))
    const after = await boot(deadSession, [toolCallResponse('c5', 'complete', { content: 'ok' })])
    const deadState = { bound: after.runtime.boundRuntime(deadSession), pending: after.runtime.pendingNotices(deadSession).map(notice => notice.reason), list: await after.runtime.list() }
    await dispose(after)
    return { liveState, deadState, doomedId: doomed.id }
  },

  async 'ac3-resume-busy'(): Promise<unknown> {
    const sessionId = `f15-resume-busy-${String(Date.now())}`
    const first = await boot(sessionId, [])
    const runtime = await auto(first)
    const pending = first.runtime.execute(sessionId, 'import time\ntime.sleep(1.2)', new AbortController().signal, 2048)
    pending.catch(() => undefined)
    await new Promise(resolve => setTimeout(resolve, 100))
    await dispose(first)
    await new Promise(resolve => setTimeout(resolve, 150))
    const resumed = await boot(sessionId, [])
    const during = await resumed.runtime.execute(sessionId, 'show_to_llm(1, size=16)', new AbortController().signal, 2048)
    await new Promise(resolve => setTimeout(resolve, 1500))
    const after = await resumed.runtime.execute(sessionId, 'show_to_llm(2, size=16)', new AbortController().signal, 2048)
    const next = await resumed.runtime.create(sessionId)
    let switched: string | undefined
    try {
      await resumed.runtime.select(sessionId, next.id, runtime.id, true)
    } catch (error) {
      switched = errorCode(error)
    }
    const list = await resumed.runtime.list()
    await dispose(resumed)
    return { during, after, switched: switched ?? null, list, runtimeId: runtime.id, nextId: next.id }
  },

  async 'ac4-errors'(): Promise<unknown> {
    const sessionId = `f15-ac4-${String(Date.now())}`
    const code = [
      'import output',
      'print("SECRET_STDOUT")',
      'output.TRUNCATION_TEMPLATE = "{SECRET_MARKER}"',
      'show_to_llm("Z" * 100, size=10)',
    ].join('\n')
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code }),
      toolCallResponse('c2', 'complete', { content: 'ok' }),
    ])
    const runtime = await auto(h)
    await send(h, 'internal')
    const tool = lastToolResult(h.adapter.requests[1])
    const ref = /ref: ([0-9a-f]{8}\/ex1_[0-9a-f-]+)/.exec(tool)?.[1]
    const page = ref === undefined ? { records: [] } : await h.runtime.logs({ ref, cursor: null })
    const logged = page.records.map(record => record.text).join('\n')
    return {
      tool,
      ref,
      loggedHasTraceback: logged.includes('Traceback') && logged.includes('output.py'),
      loggedHasSecret: logged.includes('SECRET_STDOUT') && logged.includes('SECRET_MARKER'),
      loggedKinds: page.records.map(record => record.kind),
      modelHasSecret: toolResults(h.adapter.requests[1]).join('\n').includes('SECRET'),
      toolLength: Buffer.byteLength(tool, 'utf8'),
    }
  },

  async 'ac5-budget'(): Promise<unknown> {
    const sessionId = `f15-ac5-${String(Date.now())}`
    const code = [
      'show_to_llm("X" * 5000, size=200)',
      'show_to_llm("中" * 200, size=500)',
      'show_to_llm("B" * 100, size=50)',
      'show_to_llm("C", size=1)',
      'show_to_llm("Y" * 2000, size=2000)',
    ].join('\n')
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code }),
      toolCallResponse('c2', 'complete', { content: 'X'.repeat(5000) }),
    ])
    const runtime = await auto(h)
    await send(h, 'budget')
    const executeResult = lastToolResult(h.adapter.requests[1])
    const completeResult = h.agent.session.snapshotEvents()
      .filter(event => event.type === 'tool/result')
      .flatMap(event => (event.data as { message?: { content?: { type: string, text?: string }[] } }).message?.content ?? [])
      .flatMap(block => block.type === 'text' && typeof block.text === 'string' ? [block.text] : [])
      .at(-1) ?? ''
    return {
      executeResult,
      executeBytes: Buffer.byteLength(executeResult, 'utf8'),
      completeBytes: Buffer.byteLength(completeResult, 'utf8'),
    }
  },

  async 'ac6-boundary'(): Promise<unknown> {
    const sessionId = `f15-ac6-${String(Date.now())}`
    const otherCwd = temp('f15-other-')
    process.env.WATT_FAKE_API_KEY = 'f15-fake-credential-marker'
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'import os, sys\nshow_to_llm(os.environ.get("WATT_FAKE_API_KEY", "absent"), size=64)\nshow_to_llm(" ".join(sys.argv), size=256)' }),
    ], cwd, { parent: 'f15-parent' })
    const first = await create(h)
    const beforeSelect = { state: first.state, bound: h.runtime.boundRuntime(sessionId) }
    await select(h, first.id, null, false)
    await send(h, 'env')
    const tool = lastToolResult(h.adapter.requests[1])
    const socketExists = existsSync(`/opt/wc/${first.id}.sock`)

    const otherSession = `f15-ac6b-${String(Date.now())}`
    await h.ctx.agents.create({
      sessionId: brandString<SessionId>(otherSession),
      agentOptions: { provider: 'mock', model: 'mock' },
      meta: { cwd: otherCwd, parentSession: brandString<SessionId>('f15-parent') },
      setup: async (agentCtx: Context) => { await h.ctx.agentPresets.mount(agentCtx, 'watt-code') },
    })
    const otherRuntime = await h.runtime.create(otherSession)
    let cwdCode: string | undefined
    try { await h.runtime.select(sessionId, otherRuntime.id, first.id, true) } catch (error) { cwdCode = errorCode(error) }
    let boundCode: string | undefined
    try { await h.runtime.select(otherSession, first.id, null, false) } catch (error) { boundCode = errorCode(error) }
    let staleCode: string | undefined
    try { await h.runtime.select(sessionId, otherRuntime.id, null, true) } catch (error) { staleCode = errorCode(error) }
    const second = await create(h)
    let confirmCode: string | undefined
    try { await select(h, second.id, first.id, false) } catch (error) { confirmCode = errorCode(error) }
    await select(h, second.id, first.id, true)
    const afterSwitch = await h.runtime.list()
    let deadCode: string | undefined
    try { await select(h, first.id, second.id, true) } catch (error) { deadCode = errorCode(error) }
    const storage = {
      domain: typeof (h.ctx as unknown as { storageDomain?: unknown }).storageDomain,
      sandbox: typeof (h.ctx as unknown as { sandbox?: unknown }).sandbox,
    }
    const result = { tool, beforeSelect, socketExists, cwdCode, boundCode, staleCode, confirmCode, afterSwitch, deadCode, storage }
    await dispose(h)
    return result
  },

  async 'f2-ac3-env'(): Promise<unknown> {
    // F2 AC-3 / invariant 2: the runtime environment is DSH's scrubbedParentEnv().
    const sessionId = `f2-ac3-${String(Date.now())}`
    const markers: Record<string, string> = {
      F2_PLAIN_MARKER: 'f2-plain',
      F2_FAKE_API_KEY: 'f2-fake-key',
      F2_FAKE_ACCESS_TOKEN: 'f2-fake-token',
      F2_FAKE_SECRET: 'f2-fake-secret',
      F2_FAKE_PASSWORD: 'f2-fake-password',
      f2_fake_lower_key: 'f2-fake-lower',
      DSH_F2_MARKER: 'f2-dsh',
    }
    Object.assign(process.env, markers)
    // A key that exists only in the DSH credential store, never in the launch environment.
    // Owner-only: DSH's local credential store refuses a document others can read.
    writeFileSync(join(home!, '.credentials.yaml'), 'version: 1\nrefs:\n  DEEPSEEK_API_KEY: f2-store-only-key\n', { mode: 0o600 })
    const { scrubbedParentEnv } = await import('@deepseek-ai/dsh-subprocess')
    const scrubbed = scrubbedParentEnv()
    const expected = Object.keys(scrubbed).sort()
    const code = [
      'import json, os',
      `names = ${JSON.stringify(Object.keys(markers))}`,
      `expected = set(${JSON.stringify(expected)})`,
      'report = {"markers": {n: os.environ.get(n) for n in names},',
      '          "store": any("f2-store-only-key" in v for v in os.environ.values()),',
      '          "dsh": sorted(k for k in os.environ if k.upper().startswith("DSH_")),',
      '          "extra": sorted(set(os.environ) - expected),',
      '          "missing": sorted(expected - set(os.environ)),',
      '          "path": os.environ.get("PATH")}',
      'show_to_llm(json.dumps(report), size=4096)',
    ].join('\n')
    const h = await boot(sessionId, [toolCallResponse('c1', 'execute_code', { code })])
    const runtime = await auto(h)
    await send(h, 'env')
    const tool = lastToolResult(h.adapter.requests[1])
    await dispose(h)
    return { tool, scrubbedPath: scrubbed.PATH ?? null, toolBin: join(realpathSync(home!), 'watt-code-runtimes', 'bin') }
  },

  async 'f3-rg'(): Promise<unknown> {
    // F3 AC-5 / invariant 2: DSH's packaged rg on the runtime PATH, with --no-config,
    // even when the launch PATH has no system rg.
    const sessionId = `f3-rg-${String(Date.now())}`
    const systemRg = spawnSync('/bin/sh', ['-c', 'command -v rg'], { encoding: 'utf8' }).stdout.trim()
    const dropped = systemRg === '' ? '' : dirname(systemRg)
    process.env.PATH = (process.env.PATH ?? '').split(':').filter(entry => entry !== dropped).join(':')
    const config = join(cwd!, 'rgconfig')
    writeFileSync(config, '--f3-not-a-flag\n')
    process.env.RIPGREP_CONFIG_PATH = config
    writeFileSync(join(cwd!, 'needle.txt'), 'a $x \'q\' "d" back\\slash\n')
    const { resolveRgPath } = await import('@deepseek-ai/dsh-util-ripgrep')
    const code = [
      'import json, shutil',
      'v = sh("rg --version")',
      `found = sh(r'''rg -n -F '$x '"'"'q'"'"' "d" back\\slash' .''')`,
      'report = {"version": v.returncode, "which": shutil.which("rg"),',
      '          "found": found.stdout, "foundRc": found.returncode, "args": found.args,',
      '          "script": open(shutil.which("rg")).read()}',
      'show_to_llm(json.dumps(report), size=4096)',
    ].join('\n')
    const h = await boot(sessionId, [toolCallResponse('c1', 'execute_code', { code })])
    const runtime = await auto(h)
    await send(h, 'rg')
    const tool = lastToolResult(h.adapter.requests[1])
    await h.runtime.stop(runtime.id)
    await dispose(h)
    return { tool, systemRgOnPath: dropped !== '', rg: await resolveRgPath(), toolBin: join(realpathSync(home!), 'watt-code-runtimes', 'bin') }
  },

  async 'f3-limits'(): Promise<unknown> {
    // F3 AC-4: the output limits are a global setting read at each execute_code start.
    const sessionId = `f3-limits-${String(Date.now())}`
    const tenK = 'big = "A" * 10000\nshow_to_llm(big, size=100000)\nshow_to_llm(big, size=500)'
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'show_to_llm("A" * 10000, size=100000)' }),
      toolCallResponse('c2', 'complete', { content: 'small' }),
      toolCallResponse('c3', 'execute_code', { code: tenK }),
      toolCallResponse('c4', 'complete', { content: 'D'.repeat(5000) }),
      toolCallResponse('c5', 'execute_code', { code: 'import time\ntime.sleep(1.5)\nshow_to_llm("C" * 10000, size=100000)' }),
      toolCallResponse('c6', 'complete', { content: 'done' }),
    ], cwd!, { limits: false })
    const rpc = managementRpc(h)
    const defaults = await rpc.manage({ v: 2, method: 'getLimits' })
    const refused = []
    for (const limits of [
      { v: 1, showMaxBytes: 1000, resultMaxBytes: 2048 },
      { v: 1, showMaxBytes: 8192, resultMaxBytes: 2048 },
      { v: 2, showMaxBytes: 2048, resultMaxBytes: 2048 },
    ]) refused.push(await rpc.manage({ v: 2, method: 'setLimits', limits }))
    const setSmall = await rpc.manage({ v: 2, method: 'setLimits', limits: { v: 1, showMaxBytes: 2048, resultMaxBytes: 2048 } })
    const runtime = await auto(h)
    await send(h, 'small')
    const small = lastToolResult(h.adapter.requests[1])
    await rpc.manage({ v: 2, method: 'setLimits', limits: { v: 1, showMaxBytes: 131072, resultMaxBytes: 262144 } })
    await send(h, 'large')
    const large = lastToolResult(h.adapter.requests[3])
    const completeResult = h.agent.session.snapshotEvents()
      .filter(event => event.type === 'tool/result')
      .flatMap(event => (event.data as { message?: { content?: { type: string, text?: string }[] } }).message?.content ?? [])
      .flatMap(block => block.type === 'text' && typeof block.text === 'string' ? [block.text] : [])
      .find(text => text.startsWith('DDD')) ?? ''
    // Changing the setting while a cell runs does not affect that execution.
    const idle = h.agent.whenIdle()
    h.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'midway' }], source: { kind: 'user' } }))
    await new Promise(resolve => setTimeout(resolve, 700))
    await rpc.manage({ v: 2, method: 'setLimits', limits: { v: 1, showMaxBytes: 2048, resultMaxBytes: 2048 } })
    await idle
    const midway = lastToolResult(h.adapter.requests[5])
    await rpc.manage({ v: 2, method: 'setLimits', limits: { v: 1, showMaxBytes: 32768, resultMaxBytes: 524288 } })
    await h.runtime.stop(runtime.id)
    await dispose(h)

    // A restart keeps the setting; a damaged record falls back to the defaults.
    const second = await boot(`${sessionId}-2`, [
      toolCallResponse('c1', 'execute_code', { code: 'show_to_llm("E" * 10000, size=100000)' }),
      toolCallResponse('c2', 'complete', { content: 'done' }),
    ], cwd!, { limits: false })
    const rpc2 = managementRpc(second)
    const afterRestart = await rpc2.manage({ v: 2, method: 'getLimits' })
    await (limitsStore(second.runtime) as unknown as { domain: { global: { set(value: unknown): Promise<void> } } }).domain.global.set({ v: 9, showMaxBytes: 1 })
    const badRead = await rpc2.manage({ v: 2, method: 'getLimits' })
    const runtime2 = await auto(second)
    await send(second, 'bad record')
    const badResult = lastToolResult(second.adapter.requests[1])
    const launcher = await second.runtime.logs({ runtimeId: runtime2.id, source: 'launcher', executionId: null, cursor: null })
    const repaired = await rpc2.manage({ v: 2, method: 'setLimits', limits: { v: 1, showMaxBytes: 8192, resultMaxBytes: 8192 } })
    const afterRepair = await rpc2.manage({ v: 2, method: 'getLimits' })
    await second.runtime.stop(runtime2.id)
    await dispose(second)
    return {
      defaults, refused, setSmall, small, large, completeBytes: Buffer.byteLength(completeResult, 'utf8'), midway,
      afterRestart, badRead, badResult, launcher: launcher.records.map(record => record.text).join(''), repaired, afterRepair,
    }
  },

  async 'f3-read'(): Promise<unknown> {
    // F3 AC-1: read_file is only a string; truncated by show_to_llm it continues by line number.
    const sessionId = `f3-read-${String(Date.now())}`
    writeFileSync(join(cwd!, 'secret.txt'), 'F3-READ-SENTINEL\n')
    const text = Array.from({ length: 300 }, (_, i) => `line ${String(i + 1).padStart(4, '0')} ${'x'.repeat(20)}\n`).join('')
    writeFileSync(join(cwd!, 'lines.py'), text)
    writeFileSync(join(cwd!, 'long.txt'), 'abcdefghij'.repeat(30000))
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'x = read_file("secret.txt")\nshow_to_llm(len(x), size=16)' }),
      toolCallResponse('c2', 'complete', { content: 'done' }),
    ])
    const runtime = await auto(h)
    await send(h, 'read quietly')
    const quiet = JSON.stringify(h.adapter.requests[1]?.messages ?? [])
    const request = JSON.stringify(h.adapter.requests[0] ?? {})
    const exec = async (code: string): Promise<string> => {
      const cell = await h.runtime.execute(sessionId, code, new AbortController().signal, 2048)
      return (cell as unknown as { outputs: { text: string }[] }).outputs.map(item => item.text).join('\n')
    }
    // Continue from the last visible line number, reading that line again.
    const reads: string[] = []
    let offset = 1
    for (let i = 0; i < 3; i++) {
      const shown = await exec(`show_to_llm(read_file("lines.py", offset=${String(offset)}), size=2000)`)
      reads.push(shown)
      const numbered = shown.split('\n').map(line => /^(\d+): /.exec(line)?.[1]).filter(value => value !== undefined)
      offset = Number(numbered.at(-1))
    }
    // A line too long to show is read in slices of read_file(p, offset=n, limit=1).
    await exec('r = read_file("long.txt", offset=1, limit=1)')
    const length = Number((await exec('show_to_llm(len(r), size=16)')).replace('🔵 [INFO] ', ''))
    const slices: string[] = []
    for (let start = 0; start < length; start += 1900) {
      slices.push((await exec(`show_to_llm(r[${String(start)}:${String(start + 1900)}], size=2000)`)).replace('🔵 [INFO] ', ''))
    }
    const helpCell = await h.runtime.execute(sessionId, [
      'import pydoc',
      'texts = [pydoc.render_doc(f) for f in (sh, sh_bg, read_file, write_file, edit_file, show_to_llm)]',
      'show_to_llm("\\n".join(texts), size=30000)',
    ].join('\n'), new AbortController().signal, 32768)
    const helps = (helpCell as unknown as { outputs: { text: string }[] }).outputs.map(item => item.text).join('\n')
    await h.runtime.stop(runtime.id)
    await dispose(h)
    return { quiet, request, helps, reads, text, slices, length }
  },

  async 'sp-unshown'(): Promise<unknown> {
    // system-prompt AC-1/AC-4: the real request carries the new prompt; a print gets the
    // fixed hint and its text never reaches the model.
    const sessionId = `sp-unshown-${String(Date.now())}`
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'print("sp-sentinel-7c41d9")' }),
      toolCallResponse('c2', 'execute_code', { code: 'show_to_llm("a" * 1500, size=1500)\nshow_to_llm("b" * 1500, size=1500)\nprint("sp-sentinel-7c41d9")' }),
      toolCallResponse('c3', 'execute_code', { code: 'import inspect\nshow_to_llm(inspect.getdoc(sh), size=2000)' }),
      toolCallResponse('c4', 'complete', { content: 'done' }),
    ])
    const runtime = await auto(h)
    await send(h, 'go')
    const result = {
      firstRequest: JSON.stringify(h.adapter.requests[0]),
      allRequests: JSON.stringify(h.adapter.requests),
      tools: h.adapter.requests[0]?.tools ?? [],
      printed: lastToolResult(h.adapter.requests[1]),
      over: lastToolResult(h.adapter.requests[2]),
      doc: lastToolResult(h.adapter.requests[3]),
    }
    await h.runtime.stop(runtime.id)
    await dispose(h)
    return result
  },

  async 'f2-sh'(): Promise<unknown> {
    // F2 AC-1/2/3/6: sh in a real target runtime; the model only sees what is shown.
    const sessionId = `f2-sh-${String(Date.now())}`
    mkdirSync(join(cwd!, 'sub'), { recursive: true })
    writeFileSync(join(cwd!, 'marker'), 'root')
    writeFileSync(join(cwd!, 'sub', 'marker'), 'sub')
    const other = temp('f2-other-')
    writeFileSync(join(other, 'marker'), 'other')
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'r = sh("echo f2-secret-out; echo f2-secret-err >&2")\nshow_to_llm(r.returncode, size=8)\nshow_to_llm("x" * 5000, size=100000)' }),
      toolCallResponse('c2', 'complete', { content: 'done' }),
    ])
    const runtime = await auto(h)
    await send(h, 'run sh')
    const exec = async (code: string) => h.runtime.execute(sessionId, code, new AbortController().signal, 2048)
    const cwdCell = await exec([
      'import json, os',
      `os.chdir(${JSON.stringify(other)})`,
      'show_to_llm(json.dumps([sh("cat marker").stdout, sh("cat marker", cwd="sub").stdout,',
      `  sh("cat marker", cwd=${JSON.stringify(other)}).stdout,`,
      '  (sh("cd sub; export F2_STATE=1"), sh("cat marker; echo ${F2_STATE:-unset}").stdout)[1]]), size=512)',
    ].join('\n'))
    const badCwd = await exec('sh("true", cwd="no-such-dir")')
    const envCell = await exec('show_to_llm(sh(\'echo "$NO_COLOR|$TERM|$PAGER|$GIT_PAGER"; read x; echo rc=$?; tty\').stdout, size=256)')
    const tools = h.adapter.requests[0]?.tools?.map((tool: { name: string }) => tool.name) ?? []
    const result = {
      firstRequest: JSON.stringify(h.adapter.requests[0]),
      tools,
      toolResult: lastToolResult(h.adapter.requests[1]),
      cwdCell, badCwd, envCell,
    }
    await h.runtime.stop(runtime.id)
    await dispose(h)
    return result
  },

  async 'f2-ac4-cancel'(): Promise<unknown> {
    // F2 AC-4: a real tool abort ends bash and its group; the runtime and variables stay.
    const sessionId = `f2-ac4-${String(Date.now())}`
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'kept = 5\nsh("echo $$ > bash.pid; sleep 30 & echo $! > child.pid; wait")' }),
      toolCallResponse('c2', 'complete', { content: 'ok' }),
    ])
    const runtime = await auto(h)
    const idle = h.agent.whenIdle()
    h.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'long' }], source: { kind: 'user' } }))
    const childFile = join(cwd!, 'child.pid')
    for (let i = 0; i < 250 && !(existsSync(childFile) && readFileSync(childFile, 'utf8').trim()); i++) {
      await new Promise(resolve => setTimeout(resolve, 20))
    }
    const started = Date.now()
    h.agent.cancel({ kind: 'user' })
    await idle
    const cancelMs = Date.now() - started
    const pids = ['bash.pid', 'child.pid'].map(name => Number(readFileSync(join(cwd!, name), 'utf8').trim()))
    await new Promise(resolve => setTimeout(resolve, 300))
    const alive = pids.map(pid => { try { process.kill(pid, 0); return true } catch { return false } })
    const after = await h.runtime.execute(sessionId, 'show_to_llm(kept, size=8)', new AbortController().signal, 2048)
    const listed = (await h.runtime.list()).find(entry => entry.id === runtime.id)
    const result = { cancelMs, alive, after, sameRuntime: listed?.state === 'in-use' }
    await h.runtime.stop(runtime.id)
    await dispose(h)
    return result
  },

  async 'f2-ac4-stop'(): Promise<unknown> {
    // F2 AC-4: the panel's explicit stop also ends a running sh command and its group.
    const sessionId = `f2-ac4s-${String(Date.now())}`
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'sh("echo $$ > stop-bash.pid; sleep 600 & echo $! > stop-child.pid; wait")' }),
      toolCallResponse('c2', 'complete', { content: 'ok' }),
    ])
    const runtime = await auto(h)
    const idle = h.agent.whenIdle()
    h.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'long' }], source: { kind: 'user' } }))
    const childFile = join(cwd!, 'stop-child.pid')
    for (let i = 0; i < 250 && !(existsSync(childFile) && readFileSync(childFile, 'utf8').trim()); i++) {
      await new Promise(resolve => setTimeout(resolve, 20))
    }
    const pids = ['stop-bash.pid', 'stop-child.pid'].map(name => Number(readFileSync(join(cwd!, name), 'utf8').trim()))
    const aliveBefore = pids.map(pid => { try { process.kill(pid, 0); return true } catch { return false } })
    await h.runtime.stop(runtime.id)
    await new Promise(resolve => setTimeout(resolve, 300))
    const aliveAfter = pids.map(pid => { try { process.kill(pid, 0); return true } catch { return false } })
    const listed = (await h.runtime.list()).find(entry => entry.id === runtime.id)
    await idle
    await dispose(h)
    return { aliveBefore, aliveAfter, state: listed?.state ?? null }
  },

  async 'wait-visibility-projection'(): Promise<unknown> {
    const projection = join(target!, 'packages/client/ui-conversation/src/client/conversation')
    const { ConversationNodeAssembler } = await import(pathToFileURL(join(projection, 'assembler.ts')).href)
    const { ConversationEventRegistry } = await import(pathToFileURL(join(projection, 'event-registry.ts')).href)
    const { toolDefinition } = await import(pathToFileURL(join(target!, 'packages/client/ui-chat/src/client/conversation-nodes/tool.ts')).href)
    const { waitDefinition } = await import(pathToFileURL(join(dirname(hostArtifact!), 'wait-definition.js')).href)
    const run = async (enabled: boolean) => {
      const h = await boot(`wait-visibility-projection-${String(enabled)}`, [
        toolCallResponse('c1', 'wait', { waiting_for: 'same reason' }),
        toolCallResponse('c2', 'execute_code', { code: 'job = sh_bg("sleep 2", purpose="projection fixture")' }),
        toolCallResponse('c3', 'wait', { waiting_for: 'same reason' }),
        toolCallResponse('c4', 'complete', { content: 'done' }),
      ], cwd!, { persistence: true })
      const runtime = await auto(h)
      const snapshot = () => h.agent.session.snapshotEvents().map(event => ({ type: 'event', event }))
      try {
        const registry = new ConversationEventRegistry(h.ctx)
        registry.register(toolDefinition)
        if (enabled) registry.register(waitDefinition)
        const assembler = new ConversationNodeAssembler(registry, { entries: () => [{
          target: 'chat', create: () => ({ empty: [], replace: ({ nodes }) => nodes, apply: ({ upserts }) => upserts }),
        }] })
        await send(h, 'start the fixture')
        if (h.adapter.requests.length !== 3) throw new Error('projection must run before the job wakes the next turn')
        assembler.activateTarget('chat')
        assembler.replaceWindow(snapshot(), false)
        assembler.flush()
        const projected = assembler.snapshot('chat')
        await waitFor(() => h.adapter.requests.length >= 4 && h.agent.status === 'idle', 15000)
        // Compare the full message payload, excluding only per-run transport identities.
        const normalize = (value: unknown): unknown => JSON.parse(JSON.stringify(value, (key, field) => {
          if (key === 'id' && typeof field === 'string' && /^(?:(?:jn1|rn1)_)?[0-9a-f]{8}-[0-9a-f-]{27}$/i.test(field)) return '<message-id>'
          return typeof field === 'string' ? field.replace(/(?:rt1|rn1|jn1|jb1)_[0-9a-f-]{36}/gi, '<runtime-id>') : field
        }))
        await h.ctx.sessions.flush(h.agent.session)
        await using stored = await h.ctx.sessionPersistence.open(h.agent.session.header.id, 'read')
        const persistedMessages = (await stored.read()).events.filter(event => event.surfaceOp !== undefined)
          .map(event => [event.type, event.type === 'user/message' || event.type === 'system/message' ? event.data : event.data.message])
        const nextRequest = h.adapter.requests[3].messages
        return {
          persistedMessages: normalize(persistedMessages),
          nextRequest: normalize(nextRequest),
          wakeNotice: JSON.stringify(nextRequest).includes('WATT_CODE_JOB_NOTICE_V1'),
          reasons: projected.filter(node => node.kind === 'watt-code-wait').map(node => ({ ...node.data, groupTree: node.groupTree })),
          originals: projected.filter(node => node.kind === 'tool-call' && node.data.root.call?.name === 'wait')
            .map(node => node.data.root.content.map(block => block.text).join('')),
        }
      } finally {
        await h.runtime.stop(runtime.id)
        await dispose(h)
      }
    }
    const disabled = await run(false)
    const enabled = await run(true)
    return { enabled, disabled }
  },

  async 'f25-exits'(): Promise<unknown> {
    // F2.5 AC-2/AC-3: wait rejected without jobs; wait ends the turn and a job end wakes it.
    const sessionId = `f25-exits-${String(Date.now())}`
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'wait', { waiting_for: 'nothing yet' }),
      toolCallResponse('c2', 'execute_code', { code: 'job = sh_bg("sleep 1", purpose="short sleep")\nshow_to_llm(job.id, size=64)' }),
      toolCallResponse('c3', 'wait', { waiting_for: 'the short sleep' }),
      toolCallResponse('c4', 'execute_code', { code: 'show_to_llm(job.returncode, size=8)' }),
      toolCallResponse('c5', 'complete', { content: 'done' }),
    ])
    const runtime = await auto(h)
    await send(h, 'go')
    const turnOneRequests = h.adapter.requests.length
    const turnOneEvents = events(h.agent)
    await waitFor(() => h.adapter.requests.length >= 5 && h.agent.status === 'idle', 15000)
    const result = {
      rejected: lastToolResult(h.adapter.requests[1]),
      jobId: lastToolResult(h.adapter.requests[2]).split(' ').at(-1),
      waited: lastToolResult(h.adapter.requests[3]),
      turnOneRequests,
      turnOneSteered: turnOneEvents.length > 0 && JSON.stringify(h.adapter.requests).includes('Continue using execute_code'),
      wakeRequest: JSON.stringify(h.adapter.requests[3]?.messages ?? []),
      afterWake: lastToolResult(h.adapter.requests[4]),
      notices: jobNoticeEvents(h.agent),
    }
    await h.runtime.stop(runtime.id)
    await dispose(h)
    return result
  },

  async 'f25-complete-then-end'(): Promise<unknown> {
    // F2.5 AC-1/AC-3: complete does not touch the job; its end still wakes the agent.
    const sessionId = `f25-complete-${String(Date.now())}`
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'job = sh_bg("sleep 1; echo finished", purpose="after complete")' }),
      toolCallResponse('c2', 'complete', { content: 'started it' }),
      toolCallResponse('c3', 'execute_code', { code: 'show_to_llm(job.stdout, size=32)' }),
      toolCallResponse('c4', 'complete', { content: 'collected' }),
    ])
    const runtime = await auto(h)
    await send(h, 'go')
    const afterComplete = h.adapter.requests.length
    await waitFor(() => h.adapter.requests.length >= 4 && h.agent.status === 'idle', 15000)
    const result = { afterComplete, collected: lastToolResult(h.adapter.requests[3]), notices: jobNoticeEvents(h.agent) }
    await h.runtime.stop(runtime.id)
    await dispose(h)
    return result
  },

  async 'f25-busy'(): Promise<unknown> {
    // F2.5 AC-3: a job ending while a cell runs is injected into the next step, cell untouched.
    const sessionId = `f25-busy-${String(Date.now())}`
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'job = sh_bg("sleep 1", purpose="ends during the cell")' }),
      toolCallResponse('c2', 'execute_code', { code: 'import time\ntime.sleep(3)\nshow_to_llm("slept", size=8)' }),
      toolCallResponse('c3', 'complete', { content: 'done' }),
    ])
    const runtime = await auto(h)
    const idle = h.agent.whenIdle()
    h.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'go' }], source: { kind: 'user' } }))
    // The user speaks up while the 3 s cell runs: no interruption, seen at the next step.
    await new Promise(resolve => setTimeout(resolve, 1500))
    h.agent.steer(createUserMessage({ content: [{ type: 'text', text: 'f25-user-interjection' }], source: { kind: 'user' } }))
    await idle
    await new Promise(resolve => setTimeout(resolve, 500))
    const result = {
      requests: h.adapter.requests.length,
      cellResult: lastToolResult(h.adapter.requests[2]),
      thirdRequest: JSON.stringify(h.adapter.requests[2]?.messages ?? []),
      notices: jobNoticeEvents(h.agent),
    }
    await h.runtime.stop(runtime.id)
    await dispose(h)
    return result
  },

  async 'f25-cancel-requeue'(): Promise<unknown> {
    // F2.5 AC-3: a notice queued for the next step survives the user's cancel:
    // it is not acknowledged, does not wake the agent, and reaches the next turn once.
    const sessionId = `f25-cancel-${String(Date.now())}`
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'job = sh_bg("sleep 1", purpose="ends before the cancel")' }),
      toolCallResponse('c2', 'execute_code', { code: 'import time\ntime.sleep(5)' }),
      toolCallResponse('c3', 'complete', { content: 'saw it' }),
      toolCallResponse('c4', 'complete', { content: 'should not happen' }),
    ])
    const runtime = await auto(h)
    const idle = h.agent.whenIdle()
    h.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'go' }], source: { kind: 'user' } }))
    // The job ends during the 5 s cell, so its notice waits in the next-step inbox.
    const noticeQueued = (): boolean => h.agent.inbox.nextStep.some(message => String(message.id).startsWith('jn1_'))
    await waitFor(noticeQueued, 5000)
    h.agent.cancel({ kind: 'user' })
    await idle
    const afterCancel = {
      requests: h.adapter.requests.length,
      status: h.agent.status,
      logged: jobNoticeEvents(h.agent).length,
      unacknowledged: (await (h.runtime as unknown as { manager: { pendingJobEnds(id: string): Promise<{ ended: unknown[] } | undefined> } }).manager.pendingJobEnds(sessionId))?.ended.length ?? null,
    }
    // The user carries on at once: the resumed turn's first request has the notice.
    await send(h, 'carry on')
    await new Promise(resolve => setTimeout(resolve, 800))
    const result = {
      afterCancel,
      woke: h.adapter.requests.length > 3,
      requests: h.adapter.requests.length,
      noticesInNextTurn: (JSON.stringify(h.adapter.requests[2]?.messages ?? []).match(/WATT_CODE_JOB_NOTICE_V1/g) ?? []).length,
      notices: jobNoticeEvents(h.agent).length,
      unacknowledged: (await (h.runtime as unknown as { manager: { pendingJobEnds(id: string): Promise<{ ended: unknown[] } | undefined> } }).manager.pendingJobEnds(sessionId))?.ended.length ?? null,
    }
    await h.runtime.stop(runtime.id)
    await dispose(h)
    return result
  },

  async 'f25-batch-and-kill'(): Promise<unknown> {
    // F2.5 AC-3: two jobs ending together open one turn; a model kill sends nothing.
    const sessionId = `f25-batch-${String(Date.now())}`
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', {
        code: 'a = sh_bg("sleep 1", purpose="a")\nb = sh_bg("sleep 1", purpose="b")\nk = sh_bg("sleep 30", purpose="killed")\nk.kill()',
      }),
      toolCallResponse('c2', 'wait', { waiting_for: 'a and b' }),
      toolCallResponse('c3', 'complete', { content: 'both done' }),
    ])
    const runtime = await auto(h)
    await send(h, 'go')
    await waitFor(() => h.adapter.requests.length >= 3 && h.agent.status === 'idle', 15000)
    await new Promise(resolve => setTimeout(resolve, 800))
    const result = {
      requests: h.adapter.requests.length,
      wakeRequest: JSON.stringify(h.adapter.requests[2]?.messages ?? []),
      noticesPerRequest: h.adapter.requests.map(request => (JSON.stringify(request.messages).match(/WATT_CODE_JOB_NOTICE_V1/g) ?? []).length),
      lastMessages: JSON.stringify(h.adapter.requests.at(-1)?.messages.slice(-2) ?? []).slice(0, 600),
      notices: jobNoticeEvents(h.agent),
    }
    await h.runtime.stop(runtime.id)
    await dispose(h)
    return result
  },

  async 'f25-restart'(): Promise<unknown> {
    // F2.5 AC-3: a job that ends while no host runs is delivered once after restart.
    const sessionId = `f25-restart-${String(Date.now())}`
    const first = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'job = sh_bg("sleep 2; echo f25-secret-output", purpose="spans a restart")' }),
      toolCallResponse('c2', 'wait', { waiting_for: 'the job' }),
    ])
    const runtime = await auto(first)
    await send(first, 'go')
    await dispose(first)
    await new Promise(resolve => setTimeout(resolve, 3000))
    const second = await boot(sessionId, [
      toolCallResponse('c3', 'complete', { content: 'saw it' }),
      toolCallResponse('c4', 'complete', { content: 'should not happen' }),
    ])
    await waitFor(() => second.adapter.requests.length >= 1 && second.agent.status === 'idle', 15000)
    // A second reconnect must not deliver it again.
    await (second.runtime as unknown as { manager: { connectBound(): Promise<void> } }).manager.connectBound()
    await new Promise(resolve => setTimeout(resolve, 800))
    const result = {
      requests: second.adapter.requests.length,
      wakeRequest: JSON.stringify(second.adapter.requests[0]?.messages ?? []),
      notices: jobNoticeEvents(second.agent),
    }
    await second.runtime.stop(runtime.id)
    await dispose(second)
    return result
  },

  async 'f25-sources'(): Promise<unknown> {
    // F2.5 AC-6: steer and runtime notices are notice rows, not user messages.
    const sessionId = `f25-sources-${String(Date.now())}`
    const h = await boot(sessionId, [
      textResponse('just talking'),
      toolCallResponse('c1', 'complete', { content: 'done' }),
    ])
    const runtime = await auto(h)
    await send(h, 'f25-real-user-text')
    const inserted = h.agent.session.snapshotEvents()
      .filter(event => event.type === 'user/message')
      .map(event => event.data as { id?: string, source?: unknown, content?: { text?: string }[] })
      .map(data => ({ id: data.id ?? '', source: data.source, text: (data.content ?? []).map(block => block.text ?? '').join('') }))
    await h.runtime.stop(runtime.id)
    await dispose(h)
    return { inserted }
  },

  async 'f25-panel-stop'(): Promise<unknown> {
    // F2.5 AC-4: the panel lists a running job with its paths; its stop ends the group
    // and the agent is told the user stopped it.
    const sessionId = `f25-panel-${String(Date.now())}`
    const h = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'job = sh_bg("echo $$ > panel.pid; sleep 600 & echo $! > panel-child.pid; wait", purpose="a long panel job")' }),
      toolCallResponse('c2', 'wait', { waiting_for: 'the user' }),
      toolCallResponse('c3', 'execute_code', { code: 'show_to_llm(job.returncode, size=8)' }),
      toolCallResponse('c4', 'complete', { content: 'stopped by the user' }),
    ])
    const runtime = await auto(h)
    await send(h, 'go')
    const childFile = join(cwd!, 'panel-child.pid')
    await waitFor(() => existsSync(childFile) && readFileSync(childFile, 'utf8').trim() !== '', 5000)
    const pids = ['panel.pid', 'panel-child.pid'].map(name => Number(readFileSync(join(cwd!, name), 'utf8').trim()))
    const listed = (await h.runtime.list()).find(entry => entry.id === runtime.id)
    const job = listed?.jobs[0]
    const filesExist = job === undefined ? false : existsSync(job.stdoutPath) && existsSync(job.stderrPath)
    const manager = (h.runtime as unknown as { manager: { stopJob(runtimeId: string, jobId: string): Promise<void> } }).manager
    await manager.stopJob(runtime.id, job!.id)
    await waitFor(() => h.adapter.requests.length >= 4 && h.agent.status === 'idle', 15000)
    const alive = pids.map(pid => { try { process.kill(pid, 0); return true } catch { return false } })
    const after = (await h.runtime.list()).find(entry => entry.id === runtime.id)
    let unknownCode: string | undefined
    try { await manager.stopJob(runtime.id, job!.id) } catch (error) { unknownCode = errorCode(error) }
    const result = {
      listedJobs: listed?.jobs ?? [],
      commandsLogPath: listed?.commandsLogPath ?? null,
      commandsLogExists: listed === undefined ? false : existsSync(listed.commandsLogPath),
      filesExist,
      alive,
      afterJobs: after?.jobs ?? null,
      wakeRequest: JSON.stringify(h.adapter.requests[2]?.messages ?? []),
      returncode: lastToolResult(h.adapter.requests[3]),
      notices: jobNoticeEvents(h.agent),
      unknownCode,
    }
    await h.runtime.stop(runtime.id)
    await dispose(h)
    return result
  },

  async 'f25-resume-agent'(): Promise<unknown> {
    // F2.5 AC-3: after a restart the session has no live agent; a job end resumes
    // it through the session controller and wakes it, nobody opens the session.
    const sessionId = `f25-resume-${String(Date.now())}`
    const first = await boot(sessionId, [
      toolCallResponse('c1', 'execute_code', { code: 'job = sh_bg("sleep 2", purpose="ends while DSH is down")' }),
      toolCallResponse('c2', 'wait', { waiting_for: 'the job' }),
    ])
    const runtime = await auto(first)
    await send(first, 'go')
    await dispose(first)
    await new Promise(resolve => setTimeout(resolve, 3000))
    const second = await boot(sessionId, [
      toolCallResponse('c3', 'execute_code', { code: 'show_to_llm(job.returncode, size=8)' }),
      toolCallResponse('c4', 'complete', { content: 'continued by itself' }),
    ], cwd!, { agent: false }) as Harness & { resumes: number }
    await waitFor(() => second.adapter.requests.length >= 2 && second.agent !== undefined && second.agent.status === 'idle', 15000)
    // More pokes (a reconnect) must not deliver it again.
    await (second.runtime as unknown as { manager: { connectBound(): Promise<void> } }).manager.connectBound()
    await new Promise(resolve => setTimeout(resolve, 800))
    const result = {
      resumes: second.resumes,
      requests: second.adapter.requests.length,
      wakeRequest: JSON.stringify(second.adapter.requests[0]?.messages ?? []),
      afterWake: lastToolResult(second.adapter.requests[1]),
      notices: jobNoticeEvents(second.agent),
    }
    await second.runtime.stop(runtime.id)
    await dispose(second)
    return result
  },

  async 'f2-ac5-python'(): Promise<unknown> {
    // F2 AC-5: the dedicated -I runtime Python versus the project Python sh finds on PATH.
    const sessionId = `f2-ac5-${String(Date.now())}`
    const h = await boot(sessionId, [])
    const runtime = await auto(h)
    const cell = await h.runtime.execute(sessionId, [
      'import importlib.util, json, os, platform, sys',
      'probe = "import importlib.util as u; print(u.find_spec(\'f2_ext_pkg\') is not None)"',
      'show_to_llm(json.dumps({',
      '  "executable": sys.executable, "isolated": sys.flags.isolated, "version": platform.python_version(),',
      '  "runtimeExt": importlib.util.find_spec("f2_ext_pkg") is not None,',
      '  "runtimePythonPath": importlib.util.find_spec("f2_pythonpath_pkg") is not None,',
      '  "path": os.environ.get("PATH", "").split(":")[:2], "venv": os.environ.get("VIRTUAL_ENV"),',
      '  "shExt": sh(f"python3 -c \\"{probe}\\"").stdout.strip(),',
      '}), size=1024)',
    ].join('\n'), new AbortController().signal, 2048)
    await h.runtime.stop(runtime.id)
    await dispose(h)
    return { cell }
  },

  async 'ac6-protocol'(): Promise<unknown> {
    const sessionId = `f15-proto-${String(Date.now())}`
    const h = await boot(sessionId, [])
    const runtime = await auto(h)
    const huge = `# ${'x'.repeat(1024 * 1024 + 4096)}\nshow_to_llm("huge", size=16)`
    const hugeResult = await h.runtime.execute(sessionId, huge, new AbortController().signal, 2048)
    const afterHuge = await h.runtime.list()
    const smallResult = await h.runtime.execute(sessionId, 'show_to_llm("small", size=16)', new AbortController().signal, 2048)
    const afterSmall = await h.runtime.list()
    const bigOutput = await h.runtime.execute(
      sessionId,
      'for _ in range(900):\n    show_to_llm("z" * 1800, size=2000)',
      new AbortController().signal,
      2048,
    )
    const afterBigOutput = await h.runtime.list()
    await dispose(h)
    return { hugeResult, afterHuge, smallResult, afterSmall, bigOutput, afterBigOutput }
  },

  async 'ac6-confine'(): Promise<unknown> {
    const h = await boot(`f15-conf-${String(Date.now())}`, [])
    const { realpathSync, unlinkSync } = await import('node:fs')
    const workspace = realpathSync(temp('f15-conf-ws-'))
    const runtimeDir = realpathSync(temp('f15-conf-rt-'))
    const sentinelDir = realpathSync(temp('.f15-sentinel-', homedir()))
    const sentinel = join(sentinelDir, 'sentinel.txt')
    const { writeFileSync } = await import('node:fs')
    writeFileSync(sentinel, 'readable')
    const targetFile = join(sentinelDir, 'forbidden.txt')
    const optFile = join('/opt/wc', `optwc-${String(Date.now())}.txt`)
    const script = [
      'import pathlib, sys',
      'pathlib.Path(sys.argv[1], "workspace.txt").write_text("ok")',
      'pathlib.Path(sys.argv[2], "runtime.txt").write_text("ok")',
      'pathlib.Path(sys.argv[3]).write_text("ok")',
      'print(pathlib.Path(sys.argv[5]).read_text())',
      'pathlib.Path(sys.argv[4], "forbidden.txt").write_text("no")',
    ].join('\n')
    const sandbox = (h.ctx as unknown as { sandbox: { confine(argv: string[], policy: unknown): Promise<{ argv: string[], enforcement: string }> } }).sandbox
    const confined = await sandbox.confine(
      [python!, '-c', script, workspace, runtimeDir, optFile, sentinelDir, sentinel],
      { mode: 'workspace-write', workspaceRoot: workspace, additionalWritableRoots: [runtimeDir, '/opt/wc'] },
    )
    const run = spawnSync(confined.argv[0]!, confined.argv.slice(1), { encoding: 'utf8' })
    const result = {
      enforcement: confined.enforcement,
      workspaceWrote: existsSync(join(workspace, 'workspace.txt')),
      runtimeWrote: existsSync(join(runtimeDir, 'runtime.txt')),
      optWrote: existsSync(optFile),
      sentinelWrote: existsSync(targetFile),
      readOk: run.stdout.includes('readable'),
      exit: run.status,
    }
    try { unlinkSync(optFile) } catch { /* already absent */ }
    await dispose(h)
    return result
  },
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
