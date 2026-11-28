// @ts-nocheck -- run by tsx inside a temp dir whose node_modules symlink the target
// DSH packages (f1_env.py builds it per run); the bare imports below do not resolve
// in this repository tree, so this helper is deliberately outside any tsc project.
/**
 * runtime-auto-create target-DSH harness: the real watt-code preset and host
 * plugins on the target's packages, the target's MockAdapter as the model.
 *
 * The host's Python is a small sh wrapper (exec keeps the pid and start time, so
 * the process identity is unchanged). Only when it starts a runtime server does
 * it look at two marker files: `slow` delays the start by 3 s, `fail` makes the
 * start exit 1. Nothing in the product knows about them.
 *
 * Scenarios:
 *   ac1       new session gets one in-use runtime; other preset, child session
 *             and a second concurrent trigger create none
 *   ac2       no automatic runtime after stop + restart, crash + restart, or for
 *             a session with history that never selected one
 *   ac3       a first message sent while the runtime is still starting waits
 *   ac4-fail  a failed create is not retried; manual create + select works
 *   ac4-race  a user selection made before the automatic one lands wins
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
import { chmodSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { pathToFileURL } from 'node:url'

/** Directories the scenario makes; removed when it ends, pass or fail. */
const made: string[] = []
const temp = (prefix: string) => { const dir = mkdtempSync(join(tmpdir(), prefix)); made.push(dir); return dir }

const scenario = process.argv[2]
const target = process.env.WATT_CODE_TARGET_DSH
const artifact = process.env.F1_ARTIFACT
const realPython = process.env.F1_PYTHON
const oldHome = process.env.F1_OLD_HOME
const hostArtifact = process.env.F1_HOST
const home = process.env.DSH_HOME
const dist = dirname(artifact)
const { MockAdapter, toolCallResponse, textResponse } = await import(pathToFileURL(join(target, 'packages/core/agent-loop/tests/mock-adapter.ts')).href)
const { BASE_PROBE_INSTRUCTION } = await import(pathToFileURL(join(dist, 'swap-base-probe.js')).href)
const { SELECTED_TEXT } = await import(pathToFileURL(join(dist, 'runtime-notice.js')).href)

const markers = temp('rac-markers-')
const python = join(markers, 'python')
writeFileSync(python, [
  '#!/bin/sh',
  'case "$*" in *server.py*)',
  `  [ -e '${markers}/fail' ] && exit 1`,
  `  [ -e '${markers}/slow' ] && sleep 3`,
  'esac',
  `exec '${realPython}' "$@"`,
  '',
].join('\n'))
chmodSync(python, 0o755)
const mark = (name, on) => on ? writeFileSync(join(markers, name), '') : rmSync(join(markers, name), { force: true })

const textOf = message => (message.content ?? []).map(block => block.text ?? '').join('')
const isProbe = options => options.messages.some(message => message.role === 'user' && textOf(message) === BASE_PROBE_INSTRUCTION)

class ScriptedAdapter extends MockAdapter {
  normal = []
  override async * stream(options) {
    if (isProbe(options)) {
      yield { type: 'usage', usage: { inputTokens: 1, outputTokens: 1 } }
      yield { type: 'finish', reason: { kind: 'stop' } }
      return
    }
    this.normal.push({ at: Date.now(), options })
    yield* super.stream(options)
  }
}

/** One host process: the real host plugin, the watt-code preset and a plain preset without it. */
async function boot(replies) {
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
      yield await child.agentPresets.register({ id: 'watt-code', plugins: [{ id: 'rac-agent', name: artifact, config: { oldHome } }] })
      yield await child.agentPresets.register({ id: 'plain', plugins: [] })
    },
  })
  return { ctx, adapter, runtime: ctx.wattCodeRuntime }
}

/** Create (or resume) a session's agent the way DSH does: through the agent registry under a preset. */
async function agent(h, sessionId, { cwd, preset = 'watt-code', parent, seed } = {}) {
  const handle = await h.ctx.agents.create({
    sessionId: brandString(sessionId),
    agentOptions: { provider: 'mock', model: 'mock' },
    meta: { cwd, ...parent === undefined ? {} : { parentSession: brandString(parent) } },
    ...seed === undefined ? {} : { seed },
    setup: async (agentCtx) => { await h.ctx.agentPresets.mount(agentCtx, preset) },
  })
  return handle.agent
}

async function send(a, text) {
  const idle = a.whenIdle()
  a.followup(createUserMessage({ content: [{ type: 'text', text }], source: { kind: 'user' } }))
  await idle
}

const project = () => temp('rac-cwd-')
const settle = (ms) => new Promise(resolve => setTimeout(resolve, ms))
const ofSession = (list, sessionId) => list.filter(item => item.sessionId === sessionId)
const brief = list => list.map(item => ({ id: item.id, sessionId: item.sessionId, state: item.state })).sort((a, b) => a.id.localeCompare(b.id))
const done = id => toolCallResponse(id, 'complete', { content: 'ok' })

/** Wait until the session has an in-use runtime (or the deadline passes); the elapsed ms or null. */
async function inUseWithin(h, sessionId, ms) {
  const started = Date.now()
  while (Date.now() - started < ms) {
    if (ofSession(await h.runtime.list(), sessionId).some(item => item.state === 'in-use')) return Date.now() - started
    await settle(100)
  }
  return null
}

function processOf(runtimeId) {
  const registry = JSON.parse(readFileSync(join(home, 'storage', 'watt_code_runtime.json'), 'utf8'))
  return registry?.global?.runtimes?.[runtimeId]?.process ?? null
}

const scenarios = {
  async ac1() {
    const h = await boot([])
    const cwd = project()
    const fresh = 'rac-ac1-new'
    await agent(h, fresh, { cwd })
    const elapsed = await inUseWithin(h, fresh, 15000)
    const plain = 'rac-ac1-plain'
    await agent(h, plain, { cwd, preset: 'plain' })
    const child = 'rac-ac1-child'
    await agent(h, child, { cwd, parent: fresh })
    // R2: a second trigger while one is in flight starts nothing.
    const twice = 'rac-ac1-twice'
    // A live session (create reads its mode, runtime-permissions R1); the plain preset triggers nothing itself.
    await agent(h, twice, { cwd, preset: 'plain' })
    h.runtime.autoPrepare(twice, cwd)
    h.runtime.autoPrepare(twice, cwd)
    await h.runtime.awaitAutoPrepare(twice)
    await settle(500)
    const list = await h.runtime.list()
    const result = {
      elapsed,
      fresh: ofSession(list, fresh).map(item => item.state),
      freshBound: h.runtime.boundRuntime(fresh) === ofSession(list, fresh)[0]?.id,
      plain: ofSession(list, plain).length,
      plainBinding: h.runtime.hasBinding(plain),
      child: ofSession(list, child).length,
      childBinding: h.runtime.hasBinding(child),
      twice: ofSession(list, twice).map(item => item.state),
      total: list.length,
    }
    await h.ctx.fiber.dispose()
    return result
  },

  async ac2() {
    const cwd = project()
    const result = {}
    // (a) stopped, then the host restarts and the session is opened again.
    let h = await boot([textResponse('hello')])
    await agent(h, 'rac-ac2-stopped', { cwd })
    await h.runtime.awaitAutoPrepare('rac-ac2-stopped')
    await h.runtime.stop(h.runtime.boundRuntime('rac-ac2-stopped'))
    // (b) crashed (its process group killed), then the same.
    await agent(h, 'rac-ac2-crashed', { cwd })
    await h.runtime.awaitAutoPrepare('rac-ac2-crashed')
    const crashedId = h.runtime.boundRuntime('rac-ac2-crashed')
    process.kill(-Number(processOf(crashedId).pid), 'SIGKILL')
    // Ends as soon as the death is learned; the long limit is for a loaded machine.
    const deadline = Date.now() + 30000
    while (h.runtime.boundRuntime('rac-ac2-crashed') !== undefined && Date.now() < deadline) await settle(50)
    // (c) a session with a finished turn under another preset, never given a runtime.
    const old = await agent(h, 'rac-ac2-old', { cwd, preset: 'plain' })
    await send(old, 'hi')
    const oldLog = structuredClone(old.session.snapshotEvents())
    result.oldHadTurn = oldLog.some(event => event.type === 'turn/start')
    const before = brief(await h.runtime.list())
    await h.ctx.fiber.dispose()

    h = await boot([])
    for (const id of ['rac-ac2-stopped', 'rac-ac2-crashed']) await agent(h, id, { cwd })
    await agent(h, 'rac-ac2-old', { cwd, seed: oldLog })
    for (const id of ['rac-ac2-stopped', 'rac-ac2-crashed', 'rac-ac2-old']) await h.runtime.awaitAutoPrepare(id)
    await settle(1000)
    const after = brief(await h.runtime.list())
    result.before = before
    result.after = after
    result.bound = Object.fromEntries(['rac-ac2-stopped', 'rac-ac2-crashed', 'rac-ac2-old'].map(id => [id, h.runtime.boundRuntime(id) ?? null]))
    await h.ctx.fiber.dispose()
    return result
  },

  async ac3() {
    mark('slow', true)
    const h = await boot([
      toolCallResponse('c1', 'execute_code', { code: 'show_to_llm(1, size=10)' }),
      done('c2'),
    ])
    const cwd = project()
    const createdAt = Date.now()
    const a = await agent(h, 'rac-ac3', { cwd })
    // Like a host API prompt: straight after creation, no client send lock.
    await send(a, 'Run show_to_llm(1, size=10).')
    const first = h.adapter.normal[0]
    const events = a.session.snapshotEvents()
    const results = events.filter(event => event.type === 'tool/result')
      .map(event => (event.data.message?.content ?? []).map(block => block.text ?? '').join(''))
    const firstStep = events.findIndex(event => event.type === 'step/start')
    const notice = events.findIndex(event => event.type === 'user/message' && textOf(event.data.message ?? event.data).includes(SELECTED_TEXT))
    const result = {
      firstRequestAfterMs: first.at - createdAt,
      firstRequestHasNotice: first.options.messages.some(message => message.role === 'user' && textOf(message).includes(SELECTED_TEXT)),
      noticeIndex: notice,
      firstStepIndex: firstStep,
      firstResult: results[0] ?? null,
      bound: h.runtime.boundRuntime('rac-ac3') !== undefined,
    }
    mark('slow', false)
    await h.ctx.fiber.dispose()
    return result
  },

  async 'ac4-fail'() {
    mark('fail', true)
    const h = await boot([])
    const cwd = project()
    await agent(h, 'rac-ac4-fail', { cwd })
    await h.runtime.awaitAutoPrepare('rac-ac4-fail')
    mark('fail', false)
    // No retry: nothing new appears afterwards.
    const afterFail = brief(await h.runtime.list())
    await settle(1500)
    const later = brief(await h.runtime.list())
    const bound = h.runtime.boundRuntime('rac-ac4-fail') ?? null
    // execute_code without a selection still answers no_selection on its own.
    const noSelection = await h.runtime.execute('rac-ac4-fail', 'show_to_llm(1, size=10)', new AbortController().signal, 2048)
    const manual = await h.runtime.create('rac-ac4-fail')
    await h.runtime.select('rac-ac4-fail', manual.id, null, false)
    const ran = await h.runtime.execute('rac-ac4-fail', 'show_to_llm(2, size=10)', new AbortController().signal, 2048)
    const result = {
      afterFail,
      later,
      bound,
      noSelection: noSelection.outcome,
      manualBound: h.runtime.boundRuntime('rac-ac4-fail') === manual.id,
      ran: { outcome: ran.outcome.kind, text: ran.outputs.map(output => output.text).join('') },
    }
    await h.ctx.fiber.dispose()
    return result
  },

  async 'ac4-race'() {
    const h = await boot([])
    const cwd = project()
    // A new runtime for the same directory, made before the session exists, from
    // another live session there (create needs a live session for its mode,
    // runtime-permissions R1); the plain preset creates no runtime of its own.
    await agent(h, 'rac-ac4-seed', { cwd, preset: 'plain' })
    h.runtime.ensureSession('rac-ac4-seed', cwd)
    const mine = await h.runtime.create('rac-ac4-seed')
    mark('slow', true)
    await agent(h, 'rac-ac4-race', { cwd })
    // The automatic create is starting (3 s); the user selects theirs meanwhile.
    await settle(200)
    await h.runtime.select('rac-ac4-race', mine.id, null, false)
    await h.runtime.awaitAutoPrepare('rac-ac4-race')
    mark('slow', false)
    const list = brief(await h.runtime.list())
    const result = {
      mine: mine.id,
      bound: h.runtime.boundRuntime('rac-ac4-race') ?? null,
      mineState: list.find(item => item.id === mine.id)?.state ?? null,
      others: list.filter(item => item.id !== mine.id).map(item => ({ sessionId: item.sessionId, state: item.state })),
    }
    await h.ctx.fiber.dispose()
    return result
  },
}

let result
try {
  result = await scenarios[scenario]()
} finally {
  rmSync(markers, { recursive: true, force: true })
  for (const dir of made) rmSync(dir, { recursive: true, force: true })
}
process.stdout.write(`${JSON.stringify(result)}\n`, () => process.exit(0))
