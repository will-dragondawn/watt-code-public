// @ts-nocheck -- run by tsx inside a temp dir whose node_modules symlink the target
// DSH packages (f1_env.py builds it per run); the bare imports below do not resolve
// in this repository tree, so this helper is deliberately outside any tsc project.
/**
 * preset-agnostic target-DSH harness: the real host plugin and two presets whose
 * ids are not `watt-code` (`alpha`, `beta`), both carrying the real Watt Code
 * preset plugin, with one session of each open at the same time. Each preset's
 * sessions talk to their own scripted model (providers `mock-alpha`, `mock-beta`),
 * so the two scripts never interleave.
 *
 * Scenarios:
 *   ac2          tools, automatic runtime and initial slot in both sessions
 *   ac3-idle     a job ends in idle alpha: one notice, one wake, none in beta;
 *                one pre-step per step, one steer per natural stop; the host
 *                subscribes to job ends once
 *   ac3-busy     a job ends while alpha runs: its next step has the one notice
 *   ac3-cancel   notice queued, the user cancels: the next turn has it once
 *   ac3-restart  a job ends while DSH is down: idle alpha gets it once after restart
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
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { pathToFileURL } from 'node:url'

const made = []
const temp = (prefix) => { const dir = mkdtempSync(join(tmpdir(), prefix)); made.push(dir); return dir }

const scenario = process.argv[2]
const target = process.env.WATT_CODE_TARGET_DSH
const artifact = process.env.F1_ARTIFACT
const python = process.env.F1_PYTHON
const oldHome = process.env.F1_OLD_HOME
const hostArtifact = process.env.F1_HOST
const home = process.env.DSH_HOME
const dist = dirname(artifact)
const { MockAdapter, toolCallResponse, textResponse } = await import(pathToFileURL(join(target, 'packages/core/agent-loop/tests/mock-adapter.ts')).href)
const { BASE_PROBE_INSTRUCTION } = await import(pathToFileURL(join(dist, 'swap-base-probe.js')).href)
const { STEER_SOURCE_KIND } = await import(pathToFileURL(artifact).href)

const PRESETS = ['alpha', 'beta']
const SLOT = { alpha: 'ALPHA-ROLE: review the parser.', beta: 'BETA-ROLE: write the tests.' }
const textOf = message => (message.content ?? []).map(block => block.text ?? '').join('')

/** The base probe is answered outside the script and outside `requests`. */
class ScriptedAdapter extends MockAdapter {
  override async * stream(options) {
    if (options.messages.some(m => m.role === 'user' && textOf(m) === BASE_PROBE_INSTRUCTION)) {
      yield { type: 'usage', usage: { inputTokens: 1, outputTokens: 1 } }
      yield { type: 'finish', reason: { kind: 'stop' } }
      return
    }
    yield* super.stream(options)
  }
}

/**
 * One host process: the real host, presets alpha and beta (both the Watt Code
 * preset plugin, each with its own initial slot), and a stand-in for DSH's
 * session controller that resumes a known session on demand, as DSH does after
 * a restart before anyone opens it.
 */
async function boot(scripts, cwd) {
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
  await ctx.plugin(AgentPresets, { default: 'alpha' })
  const h = { ctx, runtime: ctx.wattCodeRuntime, adapters: {}, agents: {}, resumes: {}, preSteps: {}, handed: {}, subscriptions: 0, cwd }
  // R3: one job-end subscription per process, however many presets carry the plugin.
  const manager = h.runtime.manager
  const subscribe = manager.subscribeJobEnded.bind(manager)
  manager.subscribeJobEnded = (listener) => { h.subscriptions += 1; return subscribe(listener) }
  for (const preset of PRESETS) {
    h.adapters[preset] = new ScriptedAdapter(scripts[preset] ?? [])
    ctx.llm.registerAdapter([`mock-${preset}`], h.adapters[preset])
  }
  // The preset plugin's pre-step waits for the automatic runtime first: one call per step it handles.
  const awaitAuto = h.runtime.awaitAutoPrepare.bind(h.runtime)
  h.runtime.awaitAutoPrepare = (id) => { h.preSteps[id] = (h.preSteps[id] ?? 0) + 1; return awaitAuto(id) }
  await ctx.plugin({
    inject: ['agentPresets'],
    async* apply(child) {
      for (const preset of PRESETS) {
        yield await child.agentPresets.register({
          id: preset,
          plugins: [{ id: 'watt-code-plugin', name: artifact, config: { oldHome, slots: [{ kind: 'text', text: SLOT[preset], order: 100 }] } }],
        })
      }
    },
  })
  const pending = {}
  ctx.provide('sessionController', {
    async resolveAgent(id) {
      const preset = PRESETS.find(name => id === sessionOf(name))
      if (preset === undefined) return { error: new Error('unknown session') }
      const live = ctx.agents.get(id)
      if (live !== undefined) return { agent: live }
      h.resumes[preset] = (h.resumes[preset] ?? 0) + 1
      pending[preset] ??= open(h, preset)
      return { agent: await pending[preset] }
    },
  })
  return h
}

const runId = String(Date.now())
const sessionOf = preset => `pa-${scenario}-${preset}-${runId}`

/** Create (or resume from its log) the preset's session the way DSH does. */
async function open(h, preset) {
  const handle = await h.ctx.agents.create({
    sessionId: brandString(sessionOf(preset)),
    agentOptions: { provider: `mock-${preset}`, model: 'mock' },
    meta: { cwd: h.cwd },
    setup: async (agentCtx) => { await h.ctx.agentPresets.mount(agentCtx, preset) },
  })
  const agent = handle.agent
  // Count the job notices handed to the agent: each ended job must be handed over once,
  // not once per preset plugin instance (DSH would drop a same-id copy only by timing).
  for (const method of ['followup', 'inject']) {
    const original = agent[method].bind(agent)
    agent[method] = (message) => {
      if (String(message.id).startsWith('jn1_')) h.handed[preset] = (h.handed[preset] ?? 0) + 1
      return original(message)
    }
  }
  h.agents[preset] = agent
  return agent
}

async function openBoth(h) {
  for (const preset of PRESETS) {
    await open(h, preset)
    await h.runtime.awaitAutoPrepare(sessionOf(preset))
  }
  for (const preset of PRESETS) delete h.preSteps[sessionOf(preset)]
}

function say(agent, text) {
  agent.followup(createUserMessage({ content: [{ type: 'text', text }], source: { kind: 'user' } }))
}

async function send(agent, text) {
  const idle = agent.whenIdle()
  say(agent, text)
  await idle
}

const settle = ms => new Promise(resolve => setTimeout(resolve, ms))
async function waitFor(condition, ms) {
  const deadline = Date.now() + ms
  while (!condition()) {
    if (Date.now() > deadline) throw new Error('waitFor timed out')
    await settle(50)
  }
}

const eventsOf = agent => agent.session.snapshotEvents()
const count = (agent, type) => eventsOf(agent).filter(event => event.type === type).length
const notices = agent => eventsOf(agent).filter(event => event.type === 'user/message' && String(event.data.id).startsWith('jn1_')).length
const steers = agent => eventsOf(agent).filter(event => event.type === 'user/message' && event.data?.source?.kind === STEER_SOURCE_KIND).length
const noticesIn = request => (JSON.stringify(request?.messages ?? []).match(/WATT_CODE_JOB_NOTICE_V1/g) ?? []).length

/** Per preset: logged notices, turns, steps, steers, pre-steps and model requests. */
function tally(h) {
  return Object.fromEntries(PRESETS.map(preset => {
    const agent = h.agents[preset]
    return [preset, {
      notices: notices(agent),
      turns: count(agent, 'turn/start'),
      steps: count(agent, 'step/start'),
      steers: steers(agent),
      preSteps: h.preSteps[sessionOf(preset)] ?? 0,
      requests: h.adapters[preset].requests.length,
      handed: h.handed[preset] ?? 0,
    }]
  }))
}

async function stopAll(h) {
  for (const item of await h.runtime.list()) {
    if (item.state !== 'dead') await h.runtime.stop(item.id)
  }
}

const sleepJob = (seconds) => toolCallResponse('c1', 'execute_code', { code: `job = sh_bg("sleep ${seconds}", purpose="a short sleep")` })

const scenarios = {
  async ac2() {
    const h = await boot({
      alpha: [toolCallResponse('a1', 'complete', { content: 'ok' })],
      beta: [toolCallResponse('b1', 'complete', { content: 'ok' })],
    }, temp('pa-cwd-'))
    await openBoth(h)
    for (const preset of PRESETS) await send(h.agents[preset], 'go')
    const list = await h.runtime.list()
    const result = Object.fromEntries(PRESETS.map((preset) => {
      const request = h.adapters[preset].requests.at(-1)
      const system = (request?.messages ?? []).filter(message => message.role === 'system').map(textOf).join('\n')
      const id = sessionOf(preset)
      return [preset, {
        tools: (request?.tools ?? []).map(tool => tool.name).sort(),
        runtimes: list.filter(item => item.sessionId === id).map(item => item.state),
        bound: h.runtime.boundRuntime(id) === list.find(item => item.sessionId === id)?.id,
        fixedPrompt: system.includes('# COMMAND CENTER'),
        ownSlot: system.includes(SLOT[preset]),
        otherSlot: PRESETS.some(other => other !== preset && system.includes(SLOT[other])),
      }]
    }))
    await stopAll(h)
    await h.ctx.fiber.dispose()
    return result
  },

  async 'ac3-idle'() {
    const h = await boot({
      alpha: [sleepJob(1), toolCallResponse('a2', 'complete', { content: 'started' }), toolCallResponse('a3', 'complete', { content: 'saw it' })],
      // A natural stop first: one steer, then complete.
      beta: [textResponse('thinking'), toolCallResponse('b2', 'complete', { content: 'ok' })],
    }, temp('pa-cwd-'))
    await openBoth(h)
    await send(h.agents.alpha, 'go')
    // beta works while alpha's job runs and ends.
    await send(h.agents.beta, 'go')
    await waitFor(() => h.adapters.alpha.requests.length >= 3 && h.agents.alpha.status === 'idle', 15000)
    await settle(1000)
    const result = { ...tally(h), wakeNotices: noticesIn(h.adapters.alpha.requests[2]), subscriptions: h.subscriptions }
    await stopAll(h)
    await h.ctx.fiber.dispose()
    return result
  },

  async 'ac3-busy'() {
    const h = await boot({
      alpha: [sleepJob(1), toolCallResponse('a2', 'execute_code', { code: 'import time\ntime.sleep(3)' }), toolCallResponse('a3', 'complete', { content: 'done' })],
      beta: [toolCallResponse('b1', 'complete', { content: 'ok' })],
    }, temp('pa-cwd-'))
    await openBoth(h)
    await send(h.agents.beta, 'go')
    await send(h.agents.alpha, 'go')
    await settle(1000)
    const result = { ...tally(h), nextStepNotices: noticesIn(h.adapters.alpha.requests[2]) }
    await stopAll(h)
    await h.ctx.fiber.dispose()
    return result
  },

  async 'ac3-cancel'() {
    const h = await boot({
      alpha: [
        sleepJob(1),
        toolCallResponse('a2', 'execute_code', { code: 'import time\ntime.sleep(5)' }),
        toolCallResponse('a3', 'complete', { content: 'saw it' }),
        toolCallResponse('a4', 'complete', { content: 'should not happen' }),
      ],
      beta: [toolCallResponse('b1', 'complete', { content: 'ok' })],
    }, temp('pa-cwd-'))
    await openBoth(h)
    await send(h.agents.beta, 'go')
    const alpha = h.agents.alpha
    const idle = alpha.whenIdle()
    say(alpha, 'go')
    // The job ends during the 5 s cell, so its notice waits in the next-step inbox.
    await waitFor(() => alpha.inbox.nextStep.some(message => String(message.id).startsWith('jn1_')), 5000)
    alpha.cancel({ kind: 'user' })
    await idle
    await settle(800)
    const afterCancel = tally(h)
    await send(alpha, 'carry on')
    await settle(800)
    const result = { afterCancel, ...tally(h), nextTurnNotices: noticesIn(h.adapters.alpha.requests[2]) }
    await stopAll(h)
    await h.ctx.fiber.dispose()
    return result
  },

  async 'ac3-restart'() {
    const cwd = temp('pa-cwd-')
    const first = await boot({
      alpha: [sleepJob(2), toolCallResponse('a2', 'wait', { waiting_for: 'the job' })],
      beta: [toolCallResponse('b1', 'complete', { content: 'ok' })],
    }, cwd)
    await openBoth(first)
    await send(first.agents.beta, 'go')
    await send(first.agents.alpha, 'go')
    const before = tally(first)
    await first.ctx.fiber.dispose()
    await settle(3000)
    // No live agents after the restart: the host resumes the session it delivers to.
    const second = await boot({
      alpha: [toolCallResponse('a3', 'complete', { content: 'saw it' }), toolCallResponse('a4', 'complete', { content: 'should not happen' })],
      beta: [toolCallResponse('b2', 'complete', { content: 'should not happen' })],
    }, cwd)
    await waitFor(() => second.adapters.alpha.requests.length >= 1 && second.agents.alpha?.status === 'idle', 15000)
    await settle(1000)
    if (second.agents.beta === undefined) await open(second, 'beta')
    const result = {
      before,
      resumes: second.resumes,
      wakeNotices: noticesIn(second.adapters.alpha.requests[0]),
      subscriptions: second.subscriptions,
      after: tally(second),
    }
    await stopAll(second)
    await second.ctx.fiber.dispose()
    return result
  },
}

try {
  const run = scenarios[scenario]
  if (run === undefined) throw new Error(`unknown scenario ${scenario}`)
  console.log(JSON.stringify(await run()))
} finally {
  for (const dir of made) rmSync(dir, { recursive: true, force: true })
}
process.exit(0)
