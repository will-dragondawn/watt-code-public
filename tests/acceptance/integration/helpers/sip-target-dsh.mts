// @ts-nocheck -- run by tsx inside a temp dir whose node_modules symlink the target
// DSH packages (f1_env.py builds it per run); the bare imports below do not resolve
// in this repository tree, so this helper is deliberately outside any tsc project.
/**
 * service-instructions-prompt target-DSH harness: the real watt-code host and
 * preset plugins, real runtimes, the target's MockAdapter as the model, and two
 * test services that hand out instructions from files they read on every
 * tools/list. Everything goes through the host's management RPC, as the
 * client does. The acceptance setup: `alpha` (section `a`, default order 150),
 * `beta` (sections `b1`, `b2`, default orders 250, 260; off by default), and a
 * preset `seat` with slots text 100, file 200, text 900.
 *
 * Scenarios:
 *   first     AC-1: the first request's order; opening and closing a service;
 *             the default preset; a session from before this feature
 *   sessions  AC-2: a change in one session's box, a changed global default
 *   update    AC-3: Refresh changes nothing; Update; remove and register again
 *   refusals  AC-4: every refusal, and what never refuses
 *   restore   AC-5: a host restart, a fork, a v1 apply record, what the model sees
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
import { spawn } from 'node:child_process'
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { createInterface } from 'node:readline'
import { pathToFileURL } from 'node:url'

const scenario = process.argv[2]
const target = process.env.WATT_CODE_TARGET_DSH
const artifact = process.env.F1_ARTIFACT
const python = process.env.F1_PYTHON
const oldHome = process.env.F1_OLD_HOME
const hostArtifact = process.env.F1_HOST
const home = process.env.DSH_HOME
const mockScript = process.env.F61_MOCK
const mockPython = process.env.F61_MOCK_PYTHON
const dist = dirname(artifact)
const { MockAdapter, toolCallResponse } = await import(pathToFileURL(join(target, 'packages/core/agent-loop/tests/mock-adapter.ts')).href)
const { BASE_PROBE_INSTRUCTION } = await import(pathToFileURL(join(dist, 'swap-base-probe.js')).href)

const textOf = message => (message.content ?? []).map(block => block.type === 'text' ? block.text : `<${block.type}>`).join('')
const isProbe = options => options.messages.some(message => message.role === 'user' && textOf(message) === BASE_PROBE_INSTRUCTION)
const exec = (id, code) => toolCallResponse(id, 'execute_code', { code })
const done = id => toolCallResponse(id, 'complete', { content: 'done' })
const settle = (ms = 300) => new Promise(resolve => setTimeout(resolve, ms))
const registryFile = () => join(home, 'storage', 'watt_code_runtime.json')
const { SYSTEM_PROMPT } = await import(pathToFileURL(artifact).href)

class ScriptedAdapter extends MockAdapter {
  normal = []
  override async * stream(options) {
    if (isProbe(options)) {
      yield { type: 'usage', usage: { inputTokens: 1, outputTokens: 1 } }
      yield { type: 'finish', reason: { kind: 'stop' } }
      return
    }
    this.normal.push(options)
    yield* super.stream(options)
  }
}

const mocks = new Set()
async function startMockProcess(flags = []) {
  const child = spawn(mockPython, ['-I', mockScript, '--port', '0', ...flags], { stdio: ['ignore', 'pipe', 'inherit'] })
  const url = await new Promise((resolve) => {
    createInterface({ input: child.stdout }).once('line', resolve)
    child.once('exit', () => { resolve(null) })
  })
  if (url === null) throw new Error('the test service did not start')
  mocks.add(child)
  return { url, child }
}
const startMock = async (flags = []) => (await startMockProcess(flags)).url
/** A port nothing listens on now, for a test service that must come back at the same address. */
const freePort = () => new Promise((resolve) => {
  const server = createServer()
  server.listen(0, '127.0.0.1', () => { const { port } = server.address(); server.close(() => { resolve(port) }) })
})

/** One host process: the real host plugin and two presets. */
async function boot(replies = [], { slots = PRESET_SLOTS } = {}) {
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
  const hostFiber = await ctx.plugin({ name: 'watt-code-runtime-host', inject: host.inject, apply: host.apply }, { python, oldHome })
  await ctx.plugin(AgentPresets, { default: 'watt-code' })
  const adapter = new ScriptedAdapter(replies)
  ctx.llm.registerAdapter(['mock'], adapter)
  await ctx.plugin({
    inject: ['agentPresets'],
    async* apply(child) {
      // The default preset has no slots; `seat` has the three of the acceptance setup.
      yield await child.agentPresets.register({ id: 'watt-code', plugins: [{ id: 'sip-agent', name: artifact, config: { python, oldHome } }] })
      yield await child.agentPresets.register({ id: 'seat', plugins: [{ id: 'sip-agent', name: artifact, config: { python, oldHome, slots } }] })
    },
  })
  const h = { ctx, adapter, hostFiber, host }
  h.rpc = () => ctx.wattCodeRuntimeRpc
  h.manage = request => ctx.wattCodeRuntimeRpc.manage(request)
  h.runtime = () => ctx.wattCodeRuntime
  return h
}

/** Project directories made for sessions; removed when the scenario ends. */
const projects = []
const project = () => { const dir = mkdtempSync(join(tmpdir(), 'sip-cwd-')); projects.push(dir); writeFileSync(join(dir, 'role.md'), ROLE); return dir }

/** A session with the runtime the host prepares for it (runtime-auto-create). */
async function session(h, sessionId, { preset = 'seat', cwd = project(), seed } = {}) {
  const handle = await h.ctx.agents.create({
    sessionId: brandString(sessionId),
    agentOptions: { provider: 'mock', model: 'mock' },
    meta: { cwd },
    ...seed === undefined ? {} : { seed },
    setup: async (agentCtx) => { await h.ctx.agentPresets.mount(agentCtx, preset) },
  })
  await h.runtime().awaitAutoPrepare(sessionId)
  const s = { h, agent: handle.agent, session: handle.agent.session, sessionId, cwd }
  s.manage = (method, more = {}) => h.manage({ v: 2, method, sessionId, ...more })
  return s
}

async function send(s, text) {
  const idle = s.agent.whenIdle()
  s.agent.followup(createUserMessage({ content: [{ type: 'text', text }], source: { kind: 'user' } }))
  await idle
}


const ROLE = 'You review code.\n'
const PRESET_SLOTS = [{ kind: 'text', text: 'First.', order: 100 }, { kind: 'file', path: 'role.md', order: 200 }, { kind: 'text', text: 'Last.', order: 900 }]
const header = (index, source) => `\n===== additional section ${String(index)}: ${source} =====\n`
/** The text a list of [source, content] pairs renders to, after the fixed prompt. */
const rendered = parts => parts.map(([source, content], index) => header(index + 1, source) + content + (content.endsWith('\n') ? '' : '\n')).join('')
const SLOT = { first: ['text', 'First.'], role: ['role.md', ROLE], last: ['text', 'Last.'] }
/** The system prompt of the newest model request, without the fixed part. */
const sent = (h) => {
  const system = h.adapter.normal.at(-1).messages.filter(message => message.role === 'system').map(textOf)
  if (system.length !== 1 || !system[0].startsWith(SYSTEM_PROMPT)) throw new Error(`unexpected system messages: ${JSON.stringify(system).slice(0, 300)}`)
  return system[0].slice(SYSTEM_PROMPT.length)
}
/** One turn of one request; what was sent after the fixed prompt. */
async function step(s, text = 'go') {
  s.h.adapter.script.push(done(`c${String(++replyCount)}`))
  await send(s, text)
  return sent(s.h)
}
let replyCount = 0
const value = async (promise) => { const reply = await promise; if (!reply.ok) throw new Error(`${reply.code}: ${reply.message}`); return reply.value }
const refusal = async (promise) => { const reply = await promise; return reply.ok ? { accepted: reply.value } : { code: reply.code, message: reply.message } }
const records = (s, type) => s.session.snapshotEvents().filter(event => event.type === type)
const SECTIONS = 'plugin:watt-code/service-sections'
const SLOTS = 'plugin:watt-code/prompt-slots'

/** The acceptance setup on one host: both services registered, scanned, with their default orders. */
async function setup(options) {
  const h = await boot([], options)
  const files = { alpha: join(home, 'alpha.json'), beta: join(home, 'beta.json') }
  const put = (name, sections) => { writeFileSync(files[name], JSON.stringify({ v: 1, sections })) }
  put('alpha', [{ id: 'a', title: 'Alpha rules', text: 'Use alpha first.' }])
  put('beta', [{ id: 'b1', title: 'Beta one', text: 'Beta: one.' }, { id: 'b2', title: 'Beta two', text: 'Beta: two.\n' }])
  const urls = { alpha: await startMock(['--instructions-file', files.alpha]), beta: await startMock(['--instructions-file', files.beta]) }
  await value(h.manage({ v: 2, method: 'addService', name: 'alpha', url: urls.alpha, headers: [], defaultOn: true }))
  await value(h.manage({ v: 2, method: 'addService', name: 'beta', url: urls.beta, headers: [], defaultOn: false }))
  h.setDefault = (name, sectionId, order, include = true) => h.manage({ v: 2, method: 'setSectionDefault', name, sectionId, order, include })
  await value(h.setDefault('alpha', 'a', 150))
  await value(h.setDefault('beta', 'b1', 250))
  await value(h.setDefault('beta', 'b2', 260))
  h.put = put
  h.urls = urls
  h.id = async name => (await value(h.manage({ v: 2, method: 'listServices' }))).services.find(item => item.name === name).registrationId
  h.switch = (s, registrationId, on) => s.manage('sessionServices.set', { registrationId, on })
  return h
}
const A = ['service alpha/a', 'Use alpha first.']
const B1 = ['service beta/b1', 'Beta: one.']
const B2 = ['service beta/b2', 'Beta: two.\n']

const scenarios = {
  async first() {
    const h = await setup()
    const beta = await h.id('beta')
    const s = await session(h, 'sip-first')
    const log = s.session.snapshotEvents().map(event => event.type)
    const result = { logBeforeFirstRequest: log, first: await step(s) }
    result.expectedFirst = rendered([SLOT.first, A, SLOT.role, SLOT.last])
    result.systemNodes = s.h.adapter.normal.at(-1).messages.filter(message => message.role === 'system').length
    result.switchOn = (await refusal(h.switch(s, beta, true))).accepted !== undefined
    result.opened = await step(s)
    result.expectedOpened = rendered([SLOT.first, A, SLOT.role, B1, B2, SLOT.last])
    await value(h.switch(s, beta, false))
    result.closed = await step(s)
    result.sectionRecords = records(s, SECTIONS).length
    // The default preset has no slots: the service section is there all the same.
    const plain = await session(h, 'sip-first-plain', { preset: 'watt-code' })
    result.plain = await step(plain)
    result.expectedPlain = rendered([A])
    result.plainRecords = [records(plain, SECTIONS).length, records(plain, SLOTS).length]
    // A session from before this feature: its log has a sent system prompt and no copy.
    // (The copy's place in the log is kept by a record of another plugin, so no seq changes.)
    const old = structuredClone(plain.session.snapshotEvents()).map(event => event.type === SECTIONS ? { ...event, type: 'plugin:sip-test/placeholder', data: {} } : event)
    const reopened = await session(h, 'sip-first-old', { preset: 'watt-code', seed: old, cwd: plain.cwd })
    result.oldRecordsOnOpen = records(reopened, SECTIONS).length
    result.oldCopies = (await value(reopened.manage('serviceSections.get'))).copies
    result.oldStep = await step(reopened)
    result.oldRecordsAfter = records(reopened, SECTIONS).length
    await h.ctx.fiber.dispose()
    return result
  },

  async sessions() {
    const h = await setup()
    const [alpha, beta] = [await h.id('alpha'), await h.id('beta')]
    const a = await session(h, 'sip-a')
    const b = await session(h, 'sip-b')
    await value(h.switch(a, beta, true))
    await value(h.switch(b, beta, true))
    const before = { a: await step(a), b: await step(b) }
    const moved = await value(a.manage('serviceSections.set', { registrationId: alpha, sectionId: 'a', order: 950, include: true }))
    await value(a.manage('serviceSections.set', { registrationId: beta, sectionId: 'b1', order: 250, include: false }))
    const after = { a: await step(a), b: await step(b) }
    // A new global default reaches only sessions made after it.
    await value(h.setDefault('alpha', 'a', 120))
    const afterDefault = { a: await step(a), b: await step(b) }
    const c = await session(h, 'sip-c')
    const copyC = (await value(c.manage('serviceSections.get'))).copies.find(copy => copy.name === 'alpha').sections
    const result = {
      before, after, afterDefault, c: await step(c), copyC,
      movedReplyKeys: Object.keys(moved).sort(),
      slotRecords: [records(a, SLOTS).length, records(b, SLOTS).length],
      expected: {
        both: rendered([SLOT.first, A, SLOT.role, B1, B2, SLOT.last]),
        aChanged: rendered([SLOT.first, SLOT.role, B2, SLOT.last, A]),
        c: rendered([SLOT.first, A, SLOT.role, SLOT.last]),
      },
    }
    await h.ctx.fiber.dispose()
    return result
  },

  async update() {
    const h = await setup()
    const [alpha, beta] = [await h.id('alpha'), await h.id('beta')]
    const a = await session(h, 'sip-update')
    await value(h.switch(a, beta, true))
    await value(a.manage('serviceSections.set', { registrationId: beta, sectionId: 'b1', order: 255, include: true }))
    const before = await step(a)
    // beta changes b1, drops b2 and adds b3; the user gives b3 a default order and refreshes.
    h.put('beta', [{ id: 'b1', title: 'Beta one', text: 'Beta: one, rewritten.' }, { id: 'b3', title: 'Beta three', text: 'Beta: three.' }])
    const scanned = await value(h.manage({ v: 2, method: 'scanServices' }))
    await value(h.setDefault('beta', 'b3', 270))
    const afterRefresh = await step(a)
    const boxAfterRefresh = await value(a.manage('serviceSections.get'))
    const updated = await value(a.manage('serviceSections.update', { registrationId: beta }))
    const afterUpdate = await step(a)
    // alpha is removed, then registered again.
    await value(h.manage({ v: 2, method: 'removeService', name: 'alpha' }))
    const afterRemove = await step(a)
    await value(h.manage({ v: 2, method: 'addService', name: 'alpha', url: h.urls.alpha, headers: [], defaultOn: true }))
    await value(h.setDefault('alpha', 'a', 150))
    const alphaAgain = await h.id('alpha')
    const afterAdd = await step(a)
    const boxAfterAdd = await value(a.manage('serviceSections.get'))
    const back = await value(a.manage('serviceSections.update', { registrationId: alphaAgain }))
    const afterBack = await step(a)
    const B1NEW = ['service beta/b1', 'Beta: one, rewritten.']
    const B3 = ['service beta/b3', 'Beta: three.']
    const result = {
      before, afterRefresh, afterUpdate, afterRemove, afterAdd, afterBack,
      scannedBeta: scanned.services.find(item => item.name === 'beta').instructions.sections.map(item => item.id),
      refreshReplyKeys: Object.keys(boxAfterRefresh).sort(),
      betaAfterRefresh: boxAfterRefresh.copies.find(copy => copy.name === 'beta').sections.map(item => [item.id, item.text]),
      betaAfterUpdate: updated.copies.find(copy => copy.name === 'beta').sections,
      newIdDiffers: alphaAgain !== alpha,
      updatableAfterAdd: boxAfterAdd.updatable.includes(alphaAgain),
      alphaCopiesAfterAdd: boxAfterAdd.copies.filter(copy => copy.name === 'alpha').map(copy => copy.registrationId === alpha),
      alphaCopiesAfterBack: back.copies.filter(copy => copy.name === 'alpha').map(copy => copy.registrationId === alphaAgain),
      expected: {
        before: rendered([SLOT.first, A, SLOT.role, B1, B2, SLOT.last]),
        afterUpdate: rendered([SLOT.first, A, SLOT.role, B1NEW, B3, SLOT.last]),
        afterRemove: rendered([SLOT.first, SLOT.role, B1NEW, B3, SLOT.last]),
      },
    }
    await h.ctx.fiber.dispose()
    return result
  },

  async refusals() {
    const h = await setup()
    const [alpha, beta] = [await h.id('alpha'), await h.id('beta')]
    const result = {}
    // registerPreset: a slot without an order, with a bad one, two with the same one.
    const presetIds = async () => (await h.ctx.agentPresets.list()).map(row => row.id).sort()
    const register = async (id, slots) => { try { await h.runtime().registerPreset({ id, name: id, slots }); return 'registered' } catch (error) { return error.message } }
    result.presets = {
      missing: await register('p-missing', [{ kind: 'text', text: 'a', order: 100 }, { kind: 'text', text: 'b' }]),
      tooHigh: await register('p-high', [{ kind: 'text', text: 'a', order: 10000 }]),
      twice: await register('p-twice', [{ kind: 'text', text: 'a', order: 200 }, { kind: 'file', path: 'role.md', order: 200 }]),
      good: await register('p-good', [{ kind: 'text', text: 'a', order: 100 }, { kind: 'file', path: 'role.md', order: 200 }]),
      ids: await presetIds(),
    }
    // The overlay's Apply.
    const s = await session(h, 'sip-refusals')
    const before = await step(s)
    const row = (text, order) => order === undefined ? { kind: 'text', text } : { kind: 'text', text, order }
    result.apply = {
      empty: await value(s.manage('slots.apply', { slots: [row('one', 100), row('two')] })),
      meets: await value(s.manage('slots.apply', { slots: [row('one', 100), row('two', 300), row('three', 150)] })),
      meetsClosed: await value(s.manage('slots.apply', { slots: [row('one', 250)] })),
      text: await value(s.manage('slots.apply', { slots: [row('one', '150')] })),
      unchanged: (await step(s)) === before,
      slotRecords: records(s, SLOTS).length,
    }
    // The box: a clash refuses even while the service is closed; the switch never refuses.
    const set = (registrationId, sectionId, order, include = true) => refusal(s.manage('serviceSections.set', { registrationId, sectionId, order, include }))
    result.box = {
      closedToAlpha: await set(beta, 'b1', 150),
      toSlot: await set(beta, 'b1', 900),
      tooHigh: await set(beta, 'b1', 10000),
      none: await set(beta, 'b1', null),
      sectionRecords: records(s, SECTIONS).length,
      switches: [await refusal(h.switch(s, beta, true)), await refusal(h.switch(s, beta, false)), await refusal(h.switch(s, alpha, false)), await refusal(h.switch(s, alpha, true))].map(reply => reply.accepted !== undefined),
    }
    // Update: a new section whose default order is taken in this session, then one that is too large.
    await value(s.manage('serviceSections.set', { registrationId: alpha, sectionId: 'a', order: 270, include: true }))
    h.put('beta', [{ id: 'b1', title: 'Beta one', text: 'Beta: one.' }, { id: 'b2', title: 'Beta two', text: 'Beta: two.\n' }, { id: 'b3', title: 'Beta three', text: 'three' }])
    await value(h.manage({ v: 2, method: 'scanServices' }))
    await value(h.setDefault('beta', 'b3', 270))
    result.updateClash = await refusal(s.manage('serviceSections.update', { registrationId: beta }))
    h.put('beta', [{ id: 'b1', title: 'Beta one', text: 'y'.repeat(65536) }, { id: 'b2', title: 'Beta two', text: 'Beta: two.\n' }])
    await value(h.manage({ v: 2, method: 'scanServices' }))
    result.updateTooLarge = await refusal(s.manage('serviceSections.update', { registrationId: beta }))
    result.afterUpdates = { sectionRecords: records(s, SECTIONS).length, step: await step(s), expected: rendered([SLOT.first, SLOT.role, A, SLOT.last]) }
    // Two sections may not share a default order.
    h.put('beta', [{ id: 'b1', title: 'Beta one', text: 'Beta: one.' }, { id: 'b2', title: 'Beta two', text: 'Beta: two.\n' }, { id: 'b4', title: 'Beta four', text: 'four' }])
    await value(h.manage({ v: 2, method: 'scanServices' }))
    result.defaults = {
      sameAsAlpha: await refusal(h.setDefault('beta', 'b1', 150)),
      sameService: await refusal(h.setDefault('beta', 'b2', 250)),
      itself: (await refusal(h.setDefault('beta', 'b1', 250))).accepted !== undefined,
      unknownService: await refusal(h.setDefault('gamma', 'g', 300)),
      b1: (await value(h.manage({ v: 2, method: 'listServices' }))).services.find(item => item.name === 'beta').sectionDefaults.b1,
    }
    // b4 has no default order: no new session has it, until the user sets one.
    const without = await session(h, 'sip-without')
    await value(h.switch(without, beta, true))
    const copyOf = async session_ => (await value(session_.manage('serviceSections.get'))).copies.find(copy => copy.name === 'beta').sections.map(item => item.id)
    result.unset = { copy: await copyOf(without), step: await step(without), expected: rendered([SLOT.first, A, SLOT.role, B1, B2, SLOT.last]) }
    await value(h.setDefault('beta', 'b4', 280))
    const withIt = await session(h, 'sip-with')
    await value(h.switch(withIt, beta, true))
    result.set = {
      newCopy: await copyOf(withIt),
      newStep: await step(withIt),
      oldCopyBefore: await copyOf(without),
      oldCopyAfter: (await value(without.manage('serviceSections.update', { registrationId: beta }))).copies.find(copy => copy.name === 'beta').sections.map(item => item.id),
      oldStep: await step(without),
      expected: rendered([SLOT.first, A, SLOT.role, B1, B2, ['service beta/b4', 'four'], SLOT.last]),
    }
    await h.ctx.fiber.dispose()
    // A preset slot with the order of a service's default: the slots fail alone.
    // (The second host reads the same registry: both services and alpha/a's default order 150 are in it.)
    const clash = await boot([], { slots: [{ kind: 'text', text: 'First.', order: 100 }, { kind: 'text', text: 'Clash.', order: 150 }] })
    const c = await session(clash, 'sip-clash')
    result.presetClash = { get: await value(c.manage('slots.get')), step: await step(c), expected: rendered([A]), turnEnds: c.session.snapshotEvents().filter(event => event.type === 'turn/end').map(event => event.data.reason.kind) }
    await clash.ctx.fiber.dispose()
    return result
  },

  async restore() {
    const h = await setup()
    const alpha = await h.id('alpha')
    const s = await session(h, 'sip-restore')
    await value(s.manage('serviceSections.set', { registrationId: alpha, sectionId: 'a', order: 50, include: true }))
    const before = await step(s)
    const request = s.h.adapter.normal.at(-1)
    const log = structuredClone(s.session.snapshotEvents())
    const result = {
      before,
      expected: rendered([A, SLOT.first, SLOT.role, SLOT.last]),
      // What the model was sent: no record, and no message other than the four roles.
      roles: [...new Set(request.messages.map(message => message.role))].sort(),
      leaked: JSON.stringify(request.messages).includes('plugin:watt-code') || JSON.stringify(request.messages).includes('"registrationId"'),
      logTypes: [...new Set(log.map(event => event.type).filter(type => type.startsWith('plugin:watt-code/')))].sort(),
      registryVersion: (file => (file.global ?? file).v)(JSON.parse(readFileSync(registryFile(), 'utf8'))),
    }
    await h.ctx.fiber.dispose()
    // The role file changes while the host is down: what was sent comes back from the log.
    writeFileSync(join(s.cwd, 'role.md'), 'Edited while the host was down.\n')
    const again = await boot()
    const reopened = await session(again, 'sip-restore', { seed: log, cwd: s.cwd })
    result.afterRestart = { get: await value(reopened.manage('slots.get')), step: await step(reopened), newSystemNodes: reopened.session.snapshotEvents().slice(log.length).filter(event => event.type === 'system/message').length }
    // A fork carries the parent's copy and sends what the parent sent.
    const parent = structuredClone(reopened.session.snapshotEvents())
    const child = await session(again, 'sip-restore-fork', { seed: buildForkSeed(parent, parent.at(-1).seq), cwd: s.cwd })
    result.fork = {
      copy: (await value(child.manage('serviceSections.get'))).copies.map(copy => [copy.name, copy.sections.map(item => [item.id, item.order])]),
      recordsBefore: records(child, SECTIONS).length,
      step: await step(child),
      recordsAfter: records(child, SECTIONS).length,
    }
    // A session whose apply record is v1: what was sent goes on, and it says so; an Apply recovers.
    const v1 = structuredClone(log).map(event => event.type === SLOTS ? { ...event, data: { v: 1, slots: event.data.slots.map(({ order, ...slot }) => slot) } } : event)
    const old = await session(again, 'sip-restore-v1', { seed: v1, cwd: s.cwd })
    result.v1 = { get: await value(old.manage('slots.get')), step: await step(old) }
    const applied = await value(old.manage('slots.apply', { slots: [{ kind: 'text', text: 'Again.', order: 100 }] }))
    result.v1Recovered = { ok: applied.ok, step: await step(old), expected: rendered([A, ['text', 'Again.']]), get: (await value(old.manage('slots.get'))).ok }
    await again.ctx.fiber.dispose()
    return result
  },

  // services-box-collapse AC-1: the row a session shows as needing Update, from the host's answers.
  async stale() {
    const h = await setup()
    const alpha = await h.id('alpha')
    const beta = await h.id('beta')
    const names = reply => reply.updatable.map(item => item === alpha ? 'alpha' : item === beta ? 'beta' : item)
    // A session made while alpha has no default order: its copy holds no alpha section.
    await value(h.setDefault('alpha', 'a', null))
    const a = await session(h, 'sbc-a')
    const beforeDefault = await value(a.manage('serviceSections.get'))
    const beforeStep = await step(a)
    // A session made with beta's default order, beta opened in it: nothing to mark from the start.
    const b = await session(h, 'sbc-b')
    await value(h.switch(b, beta, true))
    const opened = await value(b.manage('serviceSections.get'))
    const openedStep = await step(b)
    // The default order arrives: A's answer marks alpha, Update takes it, and the next step sends it.
    await value(h.setDefault('alpha', 'a', 150))
    const marked = await value(a.manage('serviceSections.get'))
    await value(a.manage('serviceSections.update', { registrationId: alpha }))
    const updated = await value(a.manage('serviceSections.get'))
    const afterStep = await step(a)
    const result = {
      beforeDefault: names(beforeDefault),
      beforeCopies: beforeDefault.copies.map(copy => copy.name),
      beforeStep,
      opened: names(opened),
      openedStep,
      marked: names(marked),
      markedKeys: Object.keys(marked).sort(),
      updated: names(updated),
      updatedCopy: updated.copies.find(copy => copy.name === 'alpha').sections,
      afterStep,
      expected: {
        beforeStep: rendered([SLOT.first, SLOT.role, SLOT.last]),
        openedStep: rendered([SLOT.first, SLOT.role, B1, B2, SLOT.last]),
        afterStep: rendered([SLOT.first, A, SLOT.role, SLOT.last]),
      },
    }
    await h.ctx.fiber.dispose()
    return result
  },
}

const run = scenarios[scenario]
if (run === undefined) throw new Error(`unknown scenario ${scenario}`)
let out
try {
  out = await run()
} finally {
  for (const child of mocks) child.kill('SIGKILL')
  for (const dir of projects) rmSync(dir, { recursive: true, force: true })
}
process.stdout.write(`${JSON.stringify(out)}\n`, () => process.exit(0))
