// @ts-nocheck -- run by tsx inside a temp dir whose node_modules symlink the target
// DSH packages (f1_env.py builds it per run); the bare imports below do not resolve
// in this repository tree, so this helper is deliberately outside any tsc project.
/**
 * host-services target-DSH harness: the real watt-code host and preset plugins,
 * real runtimes, the target's MockAdapter as the model, and a test plugin that
 * offers the `probe` host service the way Chat Hall will:
 * `inject: ['wattCodeRuntime']` + `ctx.effect(() => registerHostService(...))`.
 *
 * Scenarios:
 *   ac1    offer, Add, typed call through execute_code with the session id;
 *          the registration survives a host restart
 *   ac2    offered only: not in a runtime; Add then Remove: new runtimes lack it,
 *          a live one gets "not registered", the offer is addable again
 *   ac3    plugin disposed: not offered, scan and calls say "not provided";
 *          plugin back: the same registration works; the probe plugin unloads
 *          with the host plugin (sketch check 2)
 *   ac4    a v4 registry with a URL service and a runtime is read as v5; the
 *          URL service shadows a same-named offer and is forwarded as before
 *   ac5    the plugin changes its functions and Refresh marks the runtime stale
 *
 * service-instructions (the same harness; the test service takes its
 * instructions from a file it reads on every tools/list):
 *   si_validate  a refused value and an accepted one, from a URL service and from
 *                the probe; the functions are generated and called either way
 *   si_update    changed text reaches the record on Refresh and on a new runtime's
 *                scan; an unreachable service keeps the last one; a function list
 *                that cannot become a catalog still updates them
 *   si_hidden    with and without instructions the generated package, svc.help and
 *                the request sent to the model are the same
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
import { spawn } from 'node:child_process'
import { mkdtempSync, readdirSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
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
const manifestOf = id => JSON.parse(readFileSync(join(realpathSync(home), 'watt-code', 'services', 'manifests', `${id}.json`), 'utf8'))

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

/** What every probe handler saw: the function, its arguments and the session it was told. */
const calls = []
const echo = {
  name: 'echo',
  description: 'Echo the text back with the caller\'s session.',
  inputSchema: { type: 'object', properties: { text: { type: 'string' } }, required: ['text'] },
  outputSchema: { title: 'Echoed', type: 'object', properties: { text: { type: 'string' }, session: { type: ['string', 'null'] } }, required: ['text', 'session'] },
  async handler(args, context) {
    calls.push({ fn: 'echo', text: args.text, sessionId: context.sessionId })
    return { text: args.text, session: context.sessionId }
  },
}
const count = {
  name: 'count',
  description: 'How many calls the probe has answered.',
  inputSchema: { type: 'object', properties: {} },
  outputSchema: { title: 'Count', type: 'object', properties: { n: { type: 'integer' } }, required: ['n'] },
  async handler(_args, context) {
    calls.push({ fn: 'count', sessionId: context.sessionId })
    return { n: calls.length }
  },
}
const extra = { ...count, name: 'extra', description: 'Added later.' }

/** The test plugin: offers the probe for its own lifetime, like Chat Hall will. */
const probePlugin = (functions = [echo, count], name = 'probe', sections = undefined) => ({
  name: `probe-plugin-${name}`,
  inject: ['wattCodeRuntime'],
  apply(ctx) {
    ctx.effect(() => ctx.wattCodeRuntime.registerHostService({ name, description: 'A probe host service for the host-services tests.', functions, ...(sections === undefined ? {} : { sections }) }))
  },
})

/** One host process: the real host plugin, the watt-code preset, the probe plugin. */
async function boot(replies = [], { probe = true } = {}) {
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
      yield await child.agentPresets.register({ id: 'watt-code', plugins: [{ id: 'hs-agent', name: artifact, config: { python, oldHome } }] })
    },
  })
  const probeFiber = probe ? await ctx.plugin(probePlugin()) : undefined
  const h = { ctx, adapter, hostFiber, probeFiber, host }
  h.rpc = () => ctx.wattCodeRuntimeRpc
  h.manage = request => ctx.wattCodeRuntimeRpc.manage(request)
  h.runtime = () => ctx.wattCodeRuntime
  return h
}

/** Project directories made for sessions; removed when the scenario ends. */
const projects = []
const project = () => { const dir = mkdtempSync(join(tmpdir(), 'hs-cwd-')); projects.push(dir); return dir }

/** A session with the runtime the host prepares for it (runtime-auto-create). */
async function session(h, sessionId, auto = true) {
  const handle = await h.ctx.agents.create({
    sessionId: brandString(sessionId),
    agentOptions: { provider: 'mock', model: 'mock' },
    meta: { cwd: project(), ...(auto ? {} : { parentSession: brandString('hs-parent') }) },
    setup: async (agentCtx) => { await h.ctx.agentPresets.mount(agentCtx, 'watt-code') },
  })
  await h.runtime().awaitAutoPrepare(sessionId)
  return { agent: handle.agent, sessionId, runtimeId: h.runtime().boundRuntime(sessionId) }
}

async function send(s, text) {
  const idle = s.agent.whenIdle()
  s.agent.followup(createUserMessage({ content: [{ type: 'text', text }], source: { kind: 'user' } }))
  await idle
}

const toolTexts = h => h.adapter.normal.at(-1).messages.filter(message => message.role === 'tool').map(textOf).filter(text => text !== 'done')
/** Run a cell in the session's current runtime; the text it showed. */
async function cell(h, sessionId, code) {
  const result = await h.runtime().execute(sessionId, code, new AbortController().signal, 2048)
  return [result.outcome.kind, result.outcome.kind === 'ok' ? result.outputs.map(output => output.text).join('') : JSON.stringify(result.outcome)]
}
const services = async h => (await h.manage({ v: 2, method: 'listServices' })).value
const runtimeSummary = async (h, id) => (await h.manage({ v: 2, method: 'list' })).value.find(item => item.id === id)
const brief = reply => ({ services: reply.services.map(item => ({ name: item.name, kind: item.kind, registrationId: item.registrationId, url: item.url, scan: item.scan })), offers: reply.offers })

const scenarios = {
  async allowlist() {
    let h = await boot()
    const log = join(home, 'allowlist-requests.log')
    const url = await startMock(['--log', log])
    const urlCalls = () => readFileSync(log, 'utf8').split('\n').filter(line => line === 'POST tools/call').length
    await h.manage({ v: 2, method: 'addService', defaultOn: true, name: 'alpha', url, headers: [] })
    await h.manage({ v: 2, method: 'addService', defaultOn: false, name: 'beta', url, headers: [] })
    let startSlow
    let finishSlow
    const slowStarted = new Promise(resolve => { startSlow = resolve })
    const slowGate = new Promise(resolve => { finishSlow = resolve })
    await h.ctx.plugin(probePlugin([{ ...echo, async handler(args, context) {
      if (args.text === 'slow') { startSlow(); await slowGate }
      return echo.handler(args, context)
    } }], 'gamma'))
    await h.manage({ v: 2, method: 'addHostService', defaultOn: false, name: 'gamma' })
    const { services: registered } = await services(h)
    const ids = Object.fromEntries(registered.map(row => [row.name, row.registrationId]))
    const set = (s, name, on) => h.manage({ v: 2, method: 'sessionServices.set', sessionId: s, registrationId: ids[name], on })
    const get = async s => (await h.manage({ v: 2, method: 'sessionServices.get', sessionId: s })).value.services
    const a = await session(h, 'allowlist-a')
    const b = await session(h, 'allowlist-b')
    const run = code => cell(h, a.sessionId, code)
    const hidden = `
assert svc.help().splitlines() == ['# namespaces', 'alpha']
assert 'beta' not in svc.help(detail=True) and 'gamma' not in svc.help(detail=True)
def effect(code):
    try:
        return eval(code) if code.startswith('svc.') else exec(code)
    except Exception as exc:
        return type(exc).__name__ + ': ' + str(exc)
for name in ('beta', 'gamma'):
    for code in ("svc.help('NAME')", "svc.help('NAME.echo')", 'svc.NAME', 'import svc.NAME', 'from svc.NAME import echo', 'from svc import NAME'):
        assert effect(code.replace('NAME', name)).replace(name, 'ghost') == effect(code.replace('NAME', 'ghost'))
show_to_llm('hidden', size=48)`
    const out = { hidden: await run(hidden), before: await get(a.sessionId) }
    const unbound = await session(h, 'allowlist-unbound', false)
    const bindingBefore = h.runtime().hasBinding(unbound.sessionId)
    await set(unbound.sessionId, 'beta', true)
    out.beforeFirstSelection = [bindingBefore, h.runtime().hasBinding(unbound.sessionId)]
    const first = await h.runtime().create(unbound.sessionId)
    await h.runtime().select(unbound.sessionId, first.id, null, false)
    out.firstNotice = h.runtime().pendingNotices(unbound.sessionId).map(({ reason, variables }) => ({ reason, variables }))
    out.firstCell = await cell(h, unbound.sessionId, `assert hasattr(svc, 'beta')
show_to_llm('first', size=48)`)
    await set(b.sessionId, 'alpha', false)
    out.empty = await cell(h, b.sessionId, `show_to_llm(svc.help(), size=128)`)
    await set(b.sessionId, 'alpha', true)
    const events = a.agent.session.snapshotEvents().length
    await set(a.sessionId, 'beta', true)
    await set(a.sessionId, 'gamma', true)
    out.events = [events, a.agent.session.snapshotEvents().length]
    out.other = await cell(h, b.sessionId, 'show_to_llm(svc.help(), size=128)')
    out.call = await run(`from svc.beta import ask, AskRequest
from svc.gamma import echo, EchoRequest
from svc.alpha import ask as alpha_ask, AskRequest as AlphaRequest
breq = AskRequest(question='beta')
greq = EchoRequest(text='gamma')
old = svc.gamma
assert (await ask(breq)).text == 'answer to beta'
assert (await echo(greq)).text == 'gamma'
assert (await alpha_ask(AlphaRequest(question='alpha'))).text == 'answer to alpha'
show_to_llm('called', size=48)`)
    out.beforeCount = [urlCalls(), calls.length]
    out.staleBefore = (await runtimeSummary(h, a.runtimeId)).staleServices
    await set(a.sessionId, 'beta', false)
    await set(a.sessionId, 'gamma', false)
    out.hiddenAgain = await run(hidden)
    out.saved = await run(`for name, fn, req, label in [('beta', ask, breq, 'ask'), ('gamma', echo, greq, 'echo')]:
    try:
        await fn(req)
    except svc.ToolError as exc:
        assert str(exc) == f'svc.ToolError: {name}.{label}: service "{name}" is not registered'
    else:
        assert False
    try:
        await fn(None)
    except Exception as exc:
        assert str(exc).startswith('TypeError: ')
    else:
        assert False
show_to_llm('blocked', size=48)`)
    out.afterCount = [urlCalls(), calls.length]
    out.staleAfterToggle = (await runtimeSummary(h, a.runtimeId)).staleServices
    await set(a.sessionId, 'gamma', true)
    out.reopened = await run(`assert svc.gamma is old
assert (await echo(greq)).text == 'gamma'
show_to_llm('same', size=48)`)
    const running = run(`import asyncio
show_to_llm('running', size=48)
await asyncio.sleep(0.8)
assert (await alpha_ask(AlphaRequest(question='in-flight'))).text == 'answer to in-flight'
show_to_llm('completed', size=48)`)
    await new Promise(resolve => setTimeout(resolve, 200))
    await set(a.sessionId, 'alpha', false)
    out.inFlight = await running
    out.nextCell = await run(`assert not hasattr(svc, 'alpha')
show_to_llm('gone', size=48)`)
    await set(a.sessionId, 'alpha', true)
    out.background = await run(`slow = svc_bg(echo(EchoRequest(text='slow')), purpose='fixture echo')`)
    let timer
    try {
      await Promise.race([slowStarted, new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('background call did not start')), 5000) })])
      await set(a.sessionId, 'gamma', false)
      out.closedDuringBackground = await run(`assert not hasattr(svc, 'gamma')`)
    } finally {
      clearTimeout(timer)
      finishSlow()
    }
    out.backgroundResult = await run(`assert slow.result(timeout=5).text == 'slow'
show_to_llm('finished', size=48)`)
    await set(a.sessionId, 'gamma', true)
    await h.manage({ v: 2, method: 'removeService', name: 'gamma' })
    await h.manage({ v: 2, method: 'addHostService', defaultOn: false, name: 'gamma' })
    out.readded = await get(a.sessionId)
    await h.manage({ v: 2, method: 'removeService', name: 'alpha' })
    await h.manage({ v: 2, method: 'addService', defaultOn: true, name: 'alpha', url, headers: [] })
    out.staleAfterRegistration = (await runtimeSummary(h, a.runtimeId)).staleServices
    out.oldRegistration = await run(`assert 'alpha' not in svc.help()
try:
    await alpha_ask(AlphaRequest(question='old registration'))
except svc.ToolError as exc:
    assert str(exc) == 'svc.ToolError: alpha.ask: service "alpha" is not registered'
else:
    assert False
show_to_llm('stale', size=48)`)
    await set(a.sessionId, 'beta', true)
    const next = await h.runtime().create(a.sessionId)
    await h.runtime().select(a.sessionId, next.id, a.runtimeId, true)
    out.rebound = await run(`assert hasattr(svc, 'beta') and not hasattr(svc, 'gamma')
show_to_llm('rebound', size=48)`)
    await h.ctx.fiber.dispose()
    h = await boot()
    out.afterRestart = await get(a.sessionId)
    await h.ctx.fiber.dispose()
    return out
  },
  async ac1() {
    const result = {}
    let h = await boot([
      exec('c1', [
        'from svc.probe import echo, EchoRequest, Echoed',
        'r = await svc.probe.echo(EchoRequest(text="hello"))',
        'show_to_llm([type(r).__name__, isinstance(r, Echoed), r.text, r.session, sorted(EchoRequest.model_fields)], size=400)',
      ].join('\n')),
      done('c2'),
    ])
    result.before = brief(await services(h))
    result.added = brief((await h.manage({ v: 2, method: 'addHostService', defaultOn: true, name: 'probe' })).value)
    const s = await session(h, 'hs-ac1')
    result.sessionId = s.sessionId
    result.manifest = manifestOf(s.runtimeId).services.map(item => item.name)
    await send(s, 'Call the probe.')
    result.tools = toolTexts(h)
    result.callSessions = calls.filter(call => call.fn === 'echo').map(call => call.sessionId)
    await h.ctx.fiber.dispose()

    // Restart: the registration is still there and a new runtime carries the probe.
    h = await boot()
    result.afterRestart = brief(await services(h))
    const t = await session(h, 'hs-ac1-restart')
    result.restartManifest = manifestOf(t.runtimeId).services.map(item => item.name)
    result.restartCall = await cell(h, t.sessionId, 'from svc.probe import EchoRequest\nr = await svc.probe.echo(EchoRequest(text="again"))\nshow_to_llm([r.text, r.session], size=200)')
    await h.ctx.fiber.dispose()
    return result
  },

  async ac2() {
    const result = {}
    const h = await boot()
    const a = await session(h, 'hs-ac2-offered')
    result.offeredOnly = await cell(h, a.sessionId, 'show_to_llm([hasattr(svc, "probe"), "probe" in svc.help()], size=100)')
    result.offeredOnlyManifest = manifestOf(a.runtimeId).services.map(item => item.name)
    await h.manage({ v: 2, method: 'addHostService', defaultOn: true, name: 'probe' })
    const b = await session(h, 'hs-ac2-added')
    result.addedRuntime = await cell(h, b.sessionId, 'show_to_llm([hasattr(svc, "probe"), "probe" in svc.help()], size=100)')
    await cell(h, b.sessionId, 'from svc.probe import echo as retained_echo, EchoRequest')
    result.removed = brief((await h.manage({ v: 2, method: 'removeService', name: 'probe' })).value)
    const c = await session(h, 'hs-ac2-after-remove')
    result.afterRemoveRuntime = await cell(h, c.sessionId, 'show_to_llm(hasattr(svc, "probe"), size=100)')
    result.liveCall = await cell(h, b.sessionId, [
      'try:',
      '    await retained_echo(EchoRequest(text="x"))',
      'except svc.ToolError as error:',
      '    show_to_llm(str(error), size=400)',
    ].join('\n'))
    await h.ctx.fiber.dispose()
    return result
  },

  async ac3() {
    const result = {}
    const h = await boot()
    await h.manage({ v: 2, method: 'addHostService', defaultOn: true, name: 'probe' })
    const s = await session(h, 'hs-ac3')
    const registrationBefore = (await services(h)).services[0].registrationId
    await h.probeFiber.dispose()
    result.offersAfterDispose = (await services(h)).offers
    result.scanAfterDispose = (await h.manage({ v: 2, method: 'scanServices' })).value.services[0].scan
    const call = 'from svc.probe import EchoRequest\ntry:\n    r = await svc.probe.echo(EchoRequest(text="x"))\n    show_to_llm(["ok", r.text], size=200)\nexcept svc.ToolError as error:\n    show_to_llm(["error", str(error)], size=400)'
    result.callAfterDispose = await cell(h, s.sessionId, call)
    h.probeFiber = await h.ctx.plugin(probePlugin())
    result.registrationSame = (await services(h)).services[0].registrationId === registrationBefore
    result.callAfterReload = await cell(h, s.sessionId, call)
    // Sketch check 2, first half: the probe plugin is unloaded with the host plugin
    // (inject: ['wattCodeRuntime']). The host plugin cannot be applied again in the
    // same process (its storage domains stay open, pre-existing); coming back after
    // a host restart is ac1's restart half.
    const probeFiber = h.probeFiber
    const statesBefore = probeFiber.state
    await h.hostFiber.dispose()
    result.hostGone = h.ctx.get('wattCodeRuntime') === undefined
    result.probeStates = [statesBefore, probeFiber.state]
    await h.ctx.fiber.dispose()
    return result
  },

  async ac4() {
    const result = {}
    const url = await startMock()
    let h = await boot()
    await h.manage({ v: 2, method: 'addService', defaultOn: true, name: 'reader', url, headers: [] })
    const s = await session(h, 'hs-ac4')
    await h.ctx.fiber.dispose()
    // Write the registry back as v4 would have: service records v2 without kind.
    const file = JSON.parse(readFileSync(registryFile(), 'utf8'))
    const registry = file.global ?? file
    registry.v = 4
    delete registry.sessionServices
    for (const service of Object.values(registry.services)) { service.v = 2; delete service.kind; delete service.defaultOn; delete service.instructions; delete service.sectionDefaults }
    // runtime records as v4 wrote them: no sandbox (runtime-permissions R2).
    for (const runtime of Object.values(registry.runtimes)) { runtime.v = 4; delete runtime.sandbox }
    writeFileSync(registryFile(), JSON.stringify(file))
    result.wroteV4 = JSON.parse(readFileSync(registryFile(), 'utf8'))
    h = await boot()
    // A probe plugin also offers "reader": the URL service shadows it.
    await h.ctx.plugin(probePlugin([echo], 'reader'))
    const reply = await services(h)
    result.readV4 = brief(reply)
    result.runtimeServices = (await runtimeSummary(h, s.runtimeId))?.staleServices ?? null
    result.oldRuntimeCall = await cell(h, s.sessionId, 'from svc.reader import ask, AskRequest\na = await ask(AskRequest(question="still there"))\nshow_to_llm(a.text, size=200)')
    result.addShadowed = await h.manage({ v: 2, method: 'addHostService', defaultOn: true, name: 'reader' })
    // One write (the probe added), then a third host opens it again.
    await h.manage({ v: 2, method: 'addHostService', defaultOn: true, name: 'probe' })
    result.writtenVersion = (JSON.parse(readFileSync(registryFile(), 'utf8')).global ?? {}).v
    await h.ctx.fiber.dispose()
    h = await boot()
    result.reopened = brief(await services(h))
    const t = await session(h, 'hs-ac4-new')
    // R1: two names that become one Python name register fine and fail the scan.
    await h.ctx.plugin(probePlugin([{ ...echo, name: 'send-msg' }, { ...echo, name: 'send_msg' }], 'pair'))
    result.pairAdded = (await h.manage({ v: 2, method: 'addHostService', defaultOn: true, name: 'pair' })).value.services.find(item => item.name === 'pair').scan
    result.newRuntime = await cell(h, t.sessionId, 'from svc.reader import ask, AskRequest\nfrom svc.probe import EchoRequest\na = await ask(AskRequest(question="q"))\nr = await svc.probe.echo(EchoRequest(text="both"))\nshow_to_llm([bool(a.text), r.text], size=200)')
    await h.ctx.fiber.dispose()
    return result
  },

  async ac5() {
    const result = {}
    const h = await boot()
    await h.manage({ v: 2, method: 'addHostService', defaultOn: true, name: 'probe' })
    const s = await session(h, 'hs-ac5')
    result.staleBefore = (await runtimeSummary(h, s.runtimeId)).staleServices
    result.functionsBefore = (await services(h)).services[0].scan.functions
    await h.probeFiber.dispose()
    await h.ctx.plugin(probePlugin([echo, count, extra]))
    result.staleBeforeRefresh = (await runtimeSummary(h, s.runtimeId)).staleServices
    result.functionsAfter = (await h.manage({ v: 2, method: 'scanServices' })).value.services[0].scan.functions
    result.staleAfterRefresh = (await runtimeSummary(h, s.runtimeId)).staleServices
    await h.ctx.fiber.dispose()
    return result
  },
}

/** Every file under a directory, path -> text. */
function tree(root, at = '') {
  const out = {}
  for (const entry of readdirSync(join(root, at), { withFileTypes: true })) {
    const path = join(at, entry.name)
    if (entry.isDirectory()) Object.assign(out, tree(root, path))
    else out[path] = readFileSync(join(root, path), 'utf8')
  }
  return out
}
const instructionsOf = async (h, name) => (await services(h)).services.find(item => item.name === name).instructions
const askCell = 'from svc.reader import ask, AskRequest\na = await ask(AskRequest(question="q"))\nshow_to_llm([type(a).__name__, bool(a.text)], size=200)'

Object.assign(scenarios, {
  async si_validate() {
    const result = {}
    const file = join(home, 'instructions.json')
    const put = value => { writeFileSync(file, JSON.stringify(value)) }
    const h = await boot([], { probe: false })
    const url = await startMock(['--instructions-file', file])
    const plainUrl = await startMock()
    // A refused value: the service is registered, generated and callable all the same.
    put({ v: 2, sections: [] })
    const added = (await h.manage({ v: 2, method: 'addService', defaultOn: true, name: 'reader', url, headers: [] })).value.services[0]
    result.refused = { instructions: added.instructions, scan: added.scan }
    const s = await session(h, 'si-validate')
    result.refusedManifest = manifestOf(s.runtimeId).services.map(item => item.name)
    result.refusedCall = await cell(h, s.sessionId, askCell)
    // An accepted one with three sections, in the service's order.
    const three = { v: 1, sections: [{ id: 'zulu', title: 'Zulu first', text: '- z\n- zz' }, { id: 'alpha', title: 'Alpha second', text: 'a' }, { id: 'mike-2', title: 'Mike third', text: 'm\n' }] }
    put(three)
    const scanned = (await h.manage({ v: 2, method: 'scanServices' })).value.services[0]
    result.accepted = { instructions: scanned.instructions, scan: scanned.scan, expected: { sections: three.sections } }
    result.acceptedStale = (await runtimeSummary(h, s.runtimeId)).staleServices
    result.acceptedCall = await cell(h, s.sessionId, askCell)
    put({ v: 1, sections: [] })
    result.empty = (await h.manage({ v: 2, method: 'scanServices' })).value.services[0].instructions
    // A service that sends no key.
    await h.manage({ v: 2, method: 'addService', defaultOn: true, name: 'plain', url: plainUrl, headers: [] })
    result.noKey = await instructionsOf(h, 'plain')
    // Host services go the same way: sections with the offer, judged by the scan.
    const sections = [{ id: 'rules', title: 'Probe rules', text: '- call echo\n- then count' }]
    const good = await h.ctx.plugin(probePlugin([echo, count], 'probe', sections))
    result.host = (await h.manage({ v: 2, method: 'addHostService', defaultOn: true, name: 'probe' })).value.services.find(item => item.name === 'probe')
    await h.ctx.plugin(probePlugin([echo], 'bare'))
    result.hostWithout = (await h.manage({ v: 2, method: 'addHostService', defaultOn: true, name: 'bare' })).value.services.find(item => item.name === 'bare').instructions
    await good.dispose()
    await h.ctx.plugin(probePlugin([echo, count], 'probe', [{ id: 'Using', title: 'T', text: 'x' }]))
    const bad = (await h.manage({ v: 2, method: 'scanServices' })).value.services.find(item => item.name === 'probe')
    result.hostRefused = { instructions: bad.instructions, scanOk: bad.scan.ok, digestSame: bad.scan.digest === result.host.scan.digest }
    const t = await session(h, 'si-validate-host')
    result.hostCall = await cell(h, t.sessionId, 'from svc.probe import EchoRequest\nr = await svc.probe.echo(EchoRequest(text="still works"))\nshow_to_llm(r.text, size=200)')
    await h.ctx.fiber.dispose()
    return result
  },

  async si_update() {
    const result = {}
    const file = join(home, 'instructions.json')
    const put = text => { writeFileSync(file, JSON.stringify({ v: 1, sections: [{ id: 'rules', title: 'Rules', text }] })) }
    const h = await boot([], { probe: false })
    const port = await freePort()
    let mock = await startMockProcess(['--port', String(port), '--instructions-file', file])
    put('first text')
    const reader = async () => (await services(h)).services[0]
    await h.manage({ v: 2, method: 'addService', defaultOn: true, name: 'reader', url: mock.url, headers: [] })
    const first = await reader()
    result.first = first.instructions
    const s = await session(h, 'si-update')
    // The stream the panel listens to: every event makes it read the list again.
    let poked = 0
    const watch = new AbortController()
    void (async () => { try { for await (const _ of h.rpc().watchRuntimes(watch.signal)) poked += 1 } catch { /* aborted */ } })()
    await settle()
    // Refresh with nothing changed, then after the service changed only its text.
    poked = 0
    await h.manage({ v: 2, method: 'scanServices' })
    await settle()
    result.unchangedPoked = poked
    put('second text')
    poked = 0
    const refreshed = (await h.manage({ v: 2, method: 'scanServices' })).value.services[0]
    await settle()
    result.refreshed = { instructions: refreshed.instructions, digestSame: refreshed.scan.digest === first.scan.digest, stale: (await runtimeSummary(h, s.runtimeId)).staleServices, poked }
    // No Refresh: a new runtime's scan reads the next text, and the panel is told.
    put('third text')
    poked = 0
    const t = await session(h, 'si-update-new')
    await settle()
    result.onNewRuntime = { instructions: (await reader()).instructions, poked: poked > 0, stale: (await runtimeSummary(h, s.runtimeId)).staleServices, call: await cell(h, t.sessionId, askCell) }
    // The service is gone: the status says so and the last instructions stay.
    mock.child.kill('SIGKILL')
    await new Promise(resolve => mock.child.once('exit', resolve))
    put('never read')
    const gone = (await h.manage({ v: 2, method: 'scanServices' })).value.services[0]
    result.gone = { instructions: gone.instructions, scan: { ok: gone.scan.ok, error: gone.scan.error, digestSame: gone.scan.digest === first.scan.digest } }
    // Back with a function list that cannot become a catalog: the instructions it hands out are still taken.
    mock = await startMockProcess(['--port', String(port), '--instructions-file', file, '--variant', 'conflict'])
    put('fourth text')
    const unusable = (await h.manage({ v: 2, method: 'scanServices' })).value.services[0]
    result.unusable = { instructions: unusable.instructions, scan: { ok: unusable.scan.ok, error: unusable.scan.error, digest: unusable.scan.digest } }
    watch.abort()
    await h.ctx.fiber.dispose()
    return result
  },

  async si_hidden() {
    const result = {}
    const marker = 'ZEBRA-MARKER-7731'
    const file = join(home, 'instructions.json')
    const helpCell = [
      'parts = [svc.help(), svc.help(detail=True), svc.help("reader"), svc.help("reader", detail=True), svc.help("reader.ask"), svc.help("reader.ask", detail=True), svc.reader.__doc__ or "", svc.reader.ask.__doc__ or ""]',
      'show_to_llm("\\n=====\\n".join(parts), size=60000)',
    ].join('\n')
    const h = await boot([exec('c1', helpCell), done('c2'), exec('c3', helpCell), done('c4')], { probe: false })
    const url = await startMock(['--instructions-file', file])
    const generated = join(realpathSync(home), 'watt-code', 'services', 'reader')
    // Without instructions.
    const before = (await h.manage({ v: 2, method: 'addService', defaultOn: true, name: 'reader', url, headers: [] })).value.services[0]
    const s = await session(h, 'si-hidden')
    await send(s, 'Show the help.')
    const without = { instructions: before.instructions, digest: before.scan.digest, tree: tree(generated), manifest: manifestOf(s.runtimeId), request: h.adapter.normal.slice(), tools: toolTexts(h) }
    // With them: the generated package is removed first, so this scan writes it again.
    rmSync(generated, { recursive: true, force: true })
    writeFileSync(file, JSON.stringify({ v: 1, sections: [{ id: 'rules', title: `Title ${marker}`, text: `Body ${marker}\n- one` }] }))
    const after = (await h.manage({ v: 2, method: 'scanServices' })).value.services[0]
    const seenBefore = h.adapter.normal.length
    await send(s, 'Show the help.')
    const requests = h.adapter.normal.slice(seenBefore)
    const withTree = tree(generated)
    const system = options => JSON.stringify([options.system ?? null, options.messages.filter(message => message.role === 'system')])
    const toolsOf = options => JSON.stringify(options.tools ?? null)
    result.without = { instructions: without.instructions, files: Object.keys(without.tree).sort(), requests: without.request.length, help: without.tools }
    result.with = { instructions: after.instructions, digestSame: after.scan.digest === without.digest, files: Object.keys(withTree).sort(), requests: requests.length, help: toolTexts(h).slice(without.tools.length) }
    result.same = {
      tree: JSON.stringify(withTree) === JSON.stringify(without.tree),
      manifest: JSON.stringify(manifestOf(s.runtimeId)) === JSON.stringify(without.manifest),
      help: JSON.stringify(result.with.help) === JSON.stringify(without.tools),
      system: system(requests[0]) === system(without.request[0]),
      systemLength: system(requests[0]).length,
      toolDefinitions: toolsOf(requests[0]) === toolsOf(without.request[0]),
    }
    // A new session, whose runtime is created after the instructions exist.
    const t = await session(h, 'si-hidden-new')
    result.newRuntimeHelp = await cell(h, t.sessionId, helpCell)
    result.markerIn = {
      listing: JSON.stringify(after.instructions).includes(marker),
      tree: JSON.stringify(withTree).includes(marker),
      manifests: JSON.stringify([manifestOf(s.runtimeId), manifestOf(t.runtimeId)]).includes(marker),
      requests: JSON.stringify(requests).includes(marker),
      help: JSON.stringify([result.with.help, result.newRuntimeHelp]).includes(marker),
      serviceRoot: JSON.stringify(tree(join(realpathSync(home), 'watt-code', 'services'))).includes(marker),
    }
    await h.ctx.fiber.dispose()
    return result
  },
})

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
