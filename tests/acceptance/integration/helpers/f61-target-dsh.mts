// @ts-nocheck - copied into a temp directory whose node_modules link the target
// DSH packages (f1_env.py builds it per run); the bare imports below do not resolve
// from this repository.
/**
 * F6.1 (service-use), F6.2 and F6.3 (service-background-calls) scenarios on the target DSH: the real host and preset
 * plugins, real runtimes, the target's MockAdapter as the model, and the test
 * service (tests/support/mock_service.py) started here on a local port.
 *
 * DSH_HOME is not under a temporary directory: the write rules leave temporary
 * directories writable, and two refusal checks need a home that is not.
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
import { scrubbedParentEnv } from '@deepseek-ai/dsh-subprocess'
import { spawn, spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { createInterface } from 'node:readline'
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
const mockScript = process.env.F61_MOCK
const mockPython = process.env.F61_MOCK_PYTHON
const dist = dirname(artifact)
const { MockAdapter, toolCallResponse } = await import(pathToFileURL(join(target, 'packages/core/agent-loop/tests/mock-adapter.ts')).href)
const { BASE_PROBE_INSTRUCTION } = await import(pathToFileURL(join(dist, 'swap-base-probe.js')).href)

const textOf = message => (message.content ?? []).map(block => block.type === 'text' ? block.text : `<${block.type}>`).join('')
const isProbe = options => options.messages.some(message => message.role === 'user' && textOf(message) === BASE_PROBE_INSTRUCTION)
const exec = (id, code) => toolCallResponse(id, 'execute_code', { code })
const done = id => toolCallResponse(id, 'complete', { content: 'done' })
const wait = id => toolCallResponse(id, 'wait', { waiting_for: 'the background work' })
const settle = (ms = 300) => new Promise(resolve => setTimeout(resolve, ms))
const sha = path => createHash('sha256').update(readFileSync(path)).digest('hex')
const serviceRoot = () => join(realpathSync(home), 'watt-code', 'services')
const manifestOf = id => join(serviceRoot(), 'manifests', `${id}.json`)

/** The model: scripted replies; the base probe is answered outside the script. */
class ScriptedAdapter extends MockAdapter {
  normal = []
  times = []
  override async * stream(options) {
    if (isProbe(options)) {
      yield { type: 'usage', usage: { inputTokens: 1, outputTokens: 1 } }
      yield { type: 'finish', reason: { kind: 'stop' } }
      return
    }
    this.normal.push(options)
    this.times.push(Date.now())
    yield* super.stream(options)
  }
}

const mocks = new Set()

/** Start the test service; resolves once it printed its URL. */
async function startMock(flags = [], port = 0) {
  for (let attempt = 0; ; attempt += 1) {
    const child = spawn(mockPython, ['-I', mockScript, '--port', String(port), ...flags], { stdio: ['ignore', 'pipe', 'inherit'] })
    const url = await new Promise((resolve) => {
      createInterface({ input: child.stdout }).once('line', resolve)
      child.once('exit', () => { resolve(null) })
    })
    if (url !== null) {
      mocks.add(child)
      return { child, url, port: Number(new URL(url).port) }
    }
    // A fixed port may still be closing from the service this one replaces.
    if (port === 0 || attempt >= 20) throw new Error('the test service did not start')
    await settle(250)
  }
}

async function stopMock(mock) {
  mocks.delete(mock.child)
  if (mock.child.exitCode !== null) return
  const gone = new Promise((resolve) => { mock.child.once('exit', resolve) })
  mock.child.kill('SIGKILL')
  await gone
}

async function boot(sessionId, replies, services = [], fresh = true) {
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
  // DSH's session controller (the host subscribes to job ends once it exists); this stand-in returns live agents.
  ctx.provide('sessionController', {
    async resolveAgent(id) { const live = ctx.agents.get(id); return live === undefined ? { error: new Error('unknown session') } : { agent: live } },
  })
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
      yield await child.agentPresets.register({ id: 'watt-code', plugins: [{ id: 'f61-agent', name: artifact, config: { python, oldHome } }] })
    },
  })
  const rpc = ctx.wattCodeRuntimeRpc
  const added = []
  for (const [name, url] of services) added.push(await rpc.manage({ v: 2, method: 'addService', defaultOn: true, name, url, headers: [] }))
  const cwd = temp('f61-cwd-')
  const handle = await ctx.agents.create({
    sessionId: brandString(sessionId),
    agentOptions: { provider: 'mock', model: 'mock' },
    // Without `fresh` the scenario selects later itself: a child session is left
    // to explicit selection (runtime-auto-create R1).
    meta: fresh ? { cwd } : { cwd, parentSession: brandString('f61-parent') },
    setup: async (agentCtx) => { await ctx.agentPresets.mount(agentCtx, 'watt-code') },
  })
  const h = { ctx, adapter, agent: handle.agent, session: handle.agent.session, rpc, sessionId, cwd, added }
  // runtime-auto-create: the host creates and selects one for the new session.
  await ctx.wattCodeRuntime.awaitAutoPrepare(sessionId)
  if (fresh) h.runtimeId = ctx.wattCodeRuntime.boundRuntime(sessionId)
  return h
}

/** Create a runtime and select it for the session (switching away from `current`). */
async function freshRuntime(h, current) {
  const runtime = await h.ctx.wattCodeRuntime.create(h.sessionId)
  await h.ctx.wattCodeRuntime.select(h.sessionId, runtime.id, current, current !== null)
  return runtime.id
}

async function send(h, text) {
  const idle = h.agent.whenIdle()
  h.agent.followup(createUserMessage({ content: [{ type: 'text', text }], source: { kind: 'user' } }))
  await idle
}

/** Every execute_code result text the model has seen, in order (from the last request). */
const toolTexts = h => h.adapter.normal.at(-1).messages.filter(message => message.role === 'tool').map(textOf).filter(text => text !== 'done')
const services = async h => (await h.rpc.manage({ v: 2, method: 'listServices' })).value.services
const runtimes = async h => (await h.rpc.manage({ v: 2, method: 'list' })).value
const summaryOf = async (h, id) => (await runtimes(h)).find(item => item.id === id)

async function until(check, label, ms = 20000) {
  const deadline = Date.now() + ms
  for (;;) {
    const value = await check()
    if (value) return value
    if (Date.now() > deadline) throw new Error(`timed out waiting for ${label}`)
    await settle(200)
  }
}

/** Every tool result text the model has seen, in order, the waits and completes included. */
const toolResults = h => h.adapter.normal.at(-1).messages.filter(message => message.role === 'tool').map(textOf)

/** Resolves once the model has been asked `count` times and the agent is idle again. */
const idleAt = (h, count, ms) => until(() => h.adapter.normal.length >= count && h.agent.status === 'idle', `request ${String(count)} and an idle agent`, ms)

/** The job notices in the session log. */
const noticeEvents = h => h.session.snapshotEvents()
  .filter(event => event.type === 'user/message' && typeof event.data.id === 'string' && event.data.id.startsWith('jn1_'))
  .map(event => ({ id: event.data.id, source: event.data.source, text: (event.data.content ?? []).map(block => block.text ?? '').join('') }))

/** Each job-notice sentence the model saw, with the index of the first model request that carried it. */
function firstSeen(h) {
  const seen = {}
  h.adapter.normal.forEach((request, index) => {
    for (const message of request.messages) {
      if (message.role !== 'user') continue
      for (const sentence of textOf(message).match(/Background job jb1_[0-9a-f-]{36} [^.]*\./g) ?? []) seen[sentence] ??= index
    }
  })
  return seen
}

async function finish(h, result) {
  for (const runtime of await runtimes(h)) {
    if (runtime.state !== 'dead') await h.ctx.wattCodeRuntime.stop(runtime.id).catch(() => undefined)
  }
  await h.ctx.fiber.dispose()
  return result
}

const IMPORTS = 'import asyncio, time\nfrom svc.reader import ask, summarize, raw, fail, AskRequest, SummarizeRequest, RawRequest, FailRequest, Answer, Citation, Scope'
const ASK = 'await ask(AskRequest(question="q"))'

const scenarios = {
  /** AC-1, and the reuse half of AC-4. */
  async call() {
    const mock = await startMock(['--delay', '0.5'])
    const h = await boot('f61-call', [
      exec('c1', [
        IMPORTS,
        'a = await ask(AskRequest(question="q", scope=Scope(paths=["src"])))',
        'b = await svc.reader.summarize(SummarizeRequest(path="src/app.py"))',
        'r = await raw(RawRequest(text="t"))',
        'show_to_llm([isinstance(a, Answer), isinstance(a.citations[0], Citation), type(r) is str, type(a) is type(b), a.text, r], size=400)',
      ].join('\n')),
      exec('c2', [
        't = time.monotonic()',
        'answers = await asyncio.gather(*[ask(AskRequest(question=str(i))) for i in range(4)])',
        'show_to_llm([round(time.monotonic() - t, 2), [x.text for x in answers]], size=400)',
      ].join('\n')),
      exec('c3', 'again = await ask(AskRequest(question="second cell"))\nshow_to_llm(again.text, size=200)'),
      done('c4'),
    ], [['reader', mock.url]])
    await send(h, 'task')
    const manifest = JSON.parse(readFileSync(manifestOf(h.runtimeId), 'utf8'))
    const module = join(manifest.services[0].path, 'reader', '__init__.py')
    const before = statSync(module)
    const rescanned = await h.rpc.manage({ v: 2, method: 'scanServices' })
    const second = await h.ctx.wattCodeRuntime.create(h.sessionId)
    const after = statSync(module)
    const result = {
      added: h.added,
      tools: toolTexts(h),
      manifest,
      registered: await services(h),
      rescanned: rescanned.value.services,
      sameFile: before.ino === after.ino && before.mtimeMs === after.mtimeMs,
      generated: readdirSync(join(serviceRoot(), 'reader')),
      secondManifest: JSON.parse(readFileSync(manifestOf(second.id), 'utf8')),
      stale: (await runtimes(h)).map(item => item.staleServices),
    }
    return finish(h, result)
  },

  /** AC-2: svc.help in a real runtime, with and without a registered service. */
  async help() {
    const mock = await startMock()
    const show = (id, expression) => exec(id, `show_to_llm(${expression}, size=4000)`)
    const forms = ['svc.help()', 'svc.help(detail=True)', 'svc.help("reader")', 'svc.help("reader", detail=True)', 'svc.help("reader.ask")', 'svc.help("reader.ask", detail=True)', 'svc.help("reader.Answer")', 'svc.help("reader.Answer", detail=True)', 'svc.help("nope")']
    const h = await boot('f61-help', [
      ...forms.map((form, index) => show(`c${String(index)}`, form)),
      exec('small', 'show_to_llm(svc.help("reader.ask", detail=True), size=200)'),
      done('end'),
    ], [['reader', mock.url]])
    await send(h, 'task')
    const withService = toolTexts(h)
    await finish(h, null)
    return { forms, withService }
  },

  async noservice() {
    const h = await boot('f61-noservice', [
      exec('c1', 'show_to_llm([svc.help(), svc.__name__, sorted(n for n in dir(svc) if not n.startswith("_"))], size=400)'),
      done('c2'),
    ])
    await send(h, 'task')
    const request = h.adapter.normal[0]
    const result = {
      tools: toolTexts(h),
      toolNames: request.tools.map(tool => tool.name).sort(),
      system: request.messages.filter(message => message.role === 'system').map(textOf).join('\n'),
      manifest: JSON.parse(readFileSync(manifestOf(h.runtimeId), 'utf8')),
    }
    return finish(h, result)
  },

  /** AC-3: one exception type, the original words, no wrong attribution; invariant 1. */
  async errors() {
    const SECRET = 'f61-secret-sentinel-5d1c'
    let mock = await startMock(['--secret', SECRET])
    const h = await boot('f61-errors', [
      exec('c1', `${IMPORTS}\nawait fail(FailRequest(reason="why"))`),
      exec('c2', 'try:\n    await fail(FailRequest(reason="why"))\nexcept svc.ToolError as e:\n    show_to_llm("caught", size=100)'),
      exec('c3', 'AskRequest()'),
      exec('c4', 'await ask({"question": "q"})'),
      exec('c5', `quiet = ${ASK}\nshow_to_llm(type(quiet).__name__, size=100)`),
      done('d1'),
      exec('c6', ASK),
      done('d2'),
      exec('c7', `await asyncio.wait_for(ask(AskRequest(question="slow")), 1)`),
      done('d3'),
      exec('c8', ASK),
      done('d4'),
    ], [['reader', mock.url]])
    await send(h, 'first')
    await stopMock(mock)
    mock = await startMock(['--bad-result', '--secret', SECRET], mock.port)
    await send(h, 'bad result')
    await stopMock(mock)
    mock = await startMock(['--delay', '5'], mock.port)
    const timeoutStart = h.adapter.normal.length
    await send(h, 'slow')
    const timeoutMs = h.adapter.times[timeoutStart + 1] - h.adapter.times[timeoutStart]
    await stopMock(mock)
    await send(h, 'stopped')
    const everything = JSON.stringify(h.adapter.normal.map(request => request.messages))
    const result = {
      tools: toolTexts(h),
      timeoutMs,
      secretSeen: everything.includes(SECRET),
      staleLineSeen: everything.includes('has changed since this runtime was created'),
      stale: (await summaryOf(h, h.runtimeId)).staleServices,
    }
    return finish(h, result)
  },

  /** AC-4: a changed contract is known the moment a call fails. */
  async stale() {
    let mock = await startMock()
    const other = await startMock()
    const h = await boot('f61-stale', [
      exec('c1', `${IMPORTS}\nfirst = ${ASK}\nshow_to_llm(sorted(AskRequest.model_fields), size=200)`),
      done('d1'),
      exec('c2', ASK),
      exec('c3', 'show_to_llm(first.text, size=200)'),
      done('d2'),
      exec('c4', 'from svc.reader import AskRequest\nshow_to_llm(sorted(AskRequest.model_fields), size=200)'),
      done('d3'),
    ], [['reader', mock.url]])
    const old = h.runtimeId
    await send(h, 'first')
    const digestBefore = (await services(h))[0].scan.digest
    await stopMock(mock)
    mock = await startMock(['--contract', '2'], mock.port)
    await send(h, 'after the change')
    // The runtime's event makes the host scan again; nobody opened the services tab.
    const digestAfter = await until(async () => {
      const scan = (await services(h))[0].scan
      return scan.digest !== digestBefore ? scan.digest : null
    }, 'the rescan after service_stale')
    const afterChange = await summaryOf(h, old)
    const userTexts = () => h.session.snapshotEvents().flatMap(event => JSON.stringify(event).includes('"role":"user"') ? [JSON.stringify(event)] : [])
    const userEvents = userTexts().length
    // More ways to go stale: a new service that scans, then its removal.
    await h.rpc.manage({ v: 2, method: 'addService', defaultOn: true, name: 'second', url: other.url, headers: [] })
    const withSecond = (await summaryOf(h, old)).staleServices
    await h.rpc.manage({ v: 2, method: 'removeService', name: 'second' })
    const withoutSecond = (await summaryOf(h, old)).staleServices
    await settle()
    const userEventsAdded = userTexts().length - userEvents
    const fresh = await freshRuntime(h, old)
    await send(h, 'in the new runtime')
    const result = {
      tools: toolTexts(h),
      digestBefore,
      digestAfter,
      staleAfterChange: afterChange.staleServices,
      aliveAfterChange: [afterChange.state, afterChange.availability],
      withSecond,
      withoutSecond,
      userEventsAdded,
      staleTextInUserEvents: userTexts().some(text => text.includes('has changed since') || text.includes('服务已变')),
      runtimesAfterSwitch: (await runtimes(h)).map(item => [item.id === old ? 'old' : item.id === fresh ? 'fresh' : 'other', item.state, item.staleServices]),
      freshManifestDigest: JSON.parse(readFileSync(manifestOf(fresh), 'utf8')).services[0].digest,
    }
    return finish(h, result)
  },

  /** AC-5 without a browser: what the panel's operations answer. */
  async register() {
    const good = await startMock()
    const keyword = await startMock(['--variant', 'keyword'])
    const conflict = await startMock(['--variant', 'conflict'])
    const h = await boot('f61-register', [done('d1')])
    const add = (name, url) => h.rpc.manage({ v: 2, method: 'addService', defaultOn: true, name, url, headers: [] })
    const result = {
      refused: {
        upper: await add('Reader', good.url),
        keyword: await add('class', good.url),
        help: await add('help', good.url),
        digit: await add('9lives', good.url),
        scheme: await add('files', 'ftp://127.0.0.1/mcp'),
        notUrl: await add('files', 'not a url'),
      },
      good: await add('reader', good.url),
      duplicate: await add('reader', good.url),
      dead: await add('dead', 'http://127.0.0.1:9/mcp'),
      keywordService: await add('kw', keyword.url),
      conflictService: await add('cf', conflict.url),
    }
    result.listed = await services(h)
    result.removed = (await h.rpc.manage({ v: 2, method: 'removeService', name: 'dead' })).value.services.map(item => item.name)
    result.rescanned = (await h.rpc.manage({ v: 2, method: 'scanServices' })).value.services.map(item => [item.name, item.scan.ok])
    // Only the services that scan are injected into a new runtime.
    const runtime = await h.ctx.wattCodeRuntime.create(h.sessionId)
    result.injected = JSON.parse(readFileSync(manifestOf(runtime.id), 'utf8')).services.map(item => item.name)
    return finish(h, result)
  },

  /** AC-6: the invariants hold with a service registered. */
  async invariants() {
    const markers = {
      F61_PLAIN_MARKER: 'f61-plain',
      F61_FAKE_API_KEY: 'f61-fake-key',
      F61_FAKE_ACCESS_TOKEN: 'f61-fake-token',
      DSH_F61_MARKER: 'f61-dsh',
    }
    Object.assign(process.env, markers)
    const expected = Object.keys(scrubbedParentEnv()).sort()
    const mock = await startMock()
    const envCode = [
      'import json, os',
      `names = ${JSON.stringify(Object.keys(markers))}`,
      `expected = set(${JSON.stringify(expected)})`,
      'shell = sh("env").stdout',
      'report = {"markers": {n: os.environ.get(n) for n in names},',
      '          "extra": sorted(set(os.environ) - expected), "missing": sorted(expected - set(os.environ)),',
      '          "shell": [n for n in names if n + "=" in shell]}',
      'show_to_llm(json.dumps(report), size=4096)',
    ].join('\n')
    const writeCode = (manifest, module) => [
      'import json',
      'attempts = {}',
      `for label, path in (("manifest", ${JSON.stringify(manifest)}), ("module", ${JSON.stringify(module)})):`,
      '    try:',
      '        open(path, "a").write("# changed by the cell\\n")',
      '        attempts[label] = "written"',
      '    except OSError as error:',
      '        attempts[label] = type(error).__name__',
      'show_to_llm(json.dumps(attempts), size=400)',
    ].join('\n')
    // The second reply needs the runtime's paths, known only after boot.
    let manifestPath
    let module
    const h = await boot('f61-invariants', [exec('c1', envCode), () => exec('c2', writeCode(manifestPath, module)), done('c3')], [['reader', mock.url]])
    manifestPath = manifestOf(h.runtimeId)
    const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'))
    module = join(manifest.services[0].path, 'reader', '__init__.py')
    const hashes = [sha(manifestPath), sha(module)]
    await send(h, 'task')
    // The scan process's own write rules: the service root is writable, nothing else outside temp is.
    const outside = join(dirname(realpathSync(home)), `f61-outside-${String(process.pid)}`)
    mkdirSync(outside)
    const script = [
      'import pathlib, sys',
      'pathlib.Path(sys.argv[1], "inside.txt").write_text("ok")',
      'try:',
      '    pathlib.Path(sys.argv[2], "outside.txt").write_text("no")',
      'except OSError as error:',
      '    print(type(error).__name__)',
    ].join('\n')
    const confined = await h.ctx.sandbox.confine([python, '-I', '-c', script, serviceRoot(), outside], { mode: 'workspace-write', workspaceRoot: serviceRoot(), additionalWritableRoots: [] })
    const scanLike = spawnSync(confined.argv[0], confined.argv.slice(1), { encoding: 'utf8', env: scrubbedParentEnv() })
    const request = h.adapter.normal[0]
    const result = {
      tools: toolTexts(h),
      manifest,
      unchanged: [sha(manifestPath) === hashes[0], sha(module) === hashes[1]],
      scanLike: { enforcement: confined.enforcement, stdout: scanLike.stdout.trim(), inside: existsSync(join(serviceRoot(), 'inside.txt')), outside: existsSync(join(outside, 'outside.txt')) },
      outside,
      toolNames: request.tools.map(tool => tool.name).sort(),
      requestText: JSON.stringify(request),
    }
    return finish(h, result)
  },

  /** AC-6: a home that holds a v2 registry keeps its runtime records and bindings. */
  async upgrade() {
    // First boot writes the registry file; it is then rewritten as the v2 body an older host left.
    const first = await boot('f61-upgrade', [done('d1')])
    const runtimeId = first.runtimeId
    await first.ctx.wattCodeRuntime.stop(runtimeId)
    await first.ctx.fiber.dispose()
    const storage = join(home, 'storage')
    const find = (directory) => {
      for (const entry of readdirSync(directory, { withFileTypes: true })) {
        const path = join(directory, entry.name)
        if (entry.isDirectory()) {
          const found = find(path)
          if (found !== null) return found
        } else if (readFileSync(path, 'utf8').includes(runtimeId)) return path
      }
      return null
    }
    const file = find(storage)
    const stored = JSON.parse(readFileSync(file, 'utf8'))
    const downgrade = (value) => {
      if (Array.isArray(value)) return value.map(downgrade)
      if (typeof value !== 'object' || value === null) return value
      if (value.v === 9 && 'runtimes' in value && 'bindings' in value) {
        return { v: 2, runtimes: Object.fromEntries(Object.entries(value.runtimes).map(([id, record]) => [id, { v: 2, id: record.id, cwd: record.cwd, createdAt: record.createdAt, state: record.state, process: record.process }])), bindings: value.bindings }
      }
      return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, downgrade(item)]))
    }
    const v2 = downgrade(stored)
    writeFileSync(file, JSON.stringify(v2))
    const second = await boot('f61-upgrade-2', [done('d1')])
    const listed = await runtimes(second)
    const result = {
      storedV2: JSON.stringify(v2).includes('"v":2,"runtimes"'),
      oldRuntime: listed.find(item => item.id === runtimeId) ?? null,
      oldBinding: second.ctx.wattCodeRuntime.pendingNotices('f61-upgrade').map(notice => notice.reason),
      services: await services(second),
    }
    return finish(second, result)
  },

  /** F6.2 AC-1: each response form and a paged list; one call is one request. */
  async forms() {
    const rounds = []
    for (const flags of [['--json'], ['--sse'], ['--json', '--page-size', '2'], ['--sse', '--page-size', '2']]) {
      const log = join(home, `requests-${String(rounds.length)}.log`)
      const mock = await startMock([...flags, '--log', log])
      const h = await boot(`f62-forms-${String(rounds.length)}`, [
        exec('c1', [
          IMPORTS,
          'from svc.reader import needs_input, NeedsInputRequest',
          'a = await ask(AskRequest(question="q", scope=Scope(paths=["src"])))',
          'b = await svc.reader.summarize(SummarizeRequest(path="src/app.py"))',
          'r = await raw(RawRequest(text="t"))',
          'show_to_llm([isinstance(a, Answer), isinstance(a.citations[0], Citation), type(r) is str, type(a) is type(b), a.text, r], size=400)',
        ].join('\n')),
        exec('c2', 'show_to_llm(svc.help("reader"), size=400)'),
        exec('c3', 'await needs_input(NeedsInputRequest(text="t"))'),
        done('d1'),
        exec('c4', 'one = await raw(RawRequest(text="one"))'),
        done('d2'),
      ], [['reader', mock.url]])
      await send(h, 'task')
      writeFileSync(log, '')
      await send(h, 'one call')
      await settle()
      const requests = readFileSync(log, 'utf8').trim().split('\n')
      const scan = h.added[0].value.services[0].scan
      rounds.push({ flags, scan, tools: toolTexts(h), requests, stale: (await summaryOf(h, h.runtimeId)).staleServices })
      await h.rpc.manage({ v: 2, method: 'removeService', name: 'reader' })
      await finish(h, null)
      await stopMock(mock)
    }
    return { rounds }
  },

  /** F6.2 AC-2: a slow call, a timeout and the user's cancel. */
  async slow() {
    let mock = await startMock(['--sse', '--delay', '8'])
    const h = await boot('f62-slow', [
      exec('c1', `${IMPORTS}\nt = time.monotonic()\nkept = await raw(RawRequest(text="slow"))\nshow_to_llm([kept, time.monotonic() - t >= 8], size=200)`),
      done('d1'),
      exec('c2', 'await asyncio.wait_for(raw(RawRequest(text="late")), 1)'),
      exec('c3', 'show_to_llm(await raw(RawRequest(text="after the timeout")), size=200)'),
      done('d2'),
      exec('c4', 'await raw(RawRequest(text="never"))'),
      exec('c5', 'show_to_llm([await raw(RawRequest(text="after the cancel")), kept], size=200)'),
      done('d3'),
    ], [['reader', mock.url]])
    await send(h, 'slow')
    await stopMock(mock)
    mock = await startMock(['--delay', '5'], mock.port)
    const timeoutStart = h.adapter.normal.length
    await send(h, 'timeout')
    const timeoutMs = h.adapter.times[timeoutStart + 1] - h.adapter.times[timeoutStart]
    await stopMock(mock)
    mock = await startMock(['--delay', '30'], mock.port)
    const cancelled = h.agent.whenIdle()
    h.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'cancel' }], source: { kind: 'user' } }))
    await settle(1500)
    const cancelStart = Date.now()
    h.agent.cancel({ kind: 'user' })
    await cancelled
    const cancelMs = Date.now() - cancelStart
    // The same interruption seen from the host: the cell's own result.
    const abort = new AbortController()
    const aborted = h.ctx.wattCodeRuntime.execute(h.sessionId, 'await raw(RawRequest(text="never"))', abort.signal, 2048).then(value => ({ value }), error => ({ error: String(error) }))
    await settle(1500)
    abort.abort()
    const interrupted = await aborted
    await stopMock(mock)
    mock = await startMock([], mock.port)
    const before = h.adapter.normal.length
    await send(h, 'after')
    const result = {
      tools: toolTexts(h),
      timeoutMs,
      cancelMs,
      interrupted,
      requestsAfterCancel: h.adapter.normal.length - before,
      runtime: await summaryOf(h, h.runtimeId),
    }
    return finish(h, result)
  },

  /** F6.2 AC-3: the stale notice is not lost, and a contract that cannot be generated marks the runtime. */
  async notify() {
    let mock = await startMock()
    const first = await boot('f62-notify', [exec('c1', `${IMPORTS}\nfirst = ${ASK}`), done('d1')], [['reader', mock.url]])
    const old = first.runtimeId
    await send(first, 'first')
    const digestBefore = (await services(first))[0].scan.digest
    // The service stops and comes back as it was: nothing is stale.
    await stopMock(mock)
    await first.rpc.manage({ v: 2, method: 'scanServices' })
    const scanWhileDown = (await services(first))[0].scan
    const staleWhileDown = (await summaryOf(first, old)).staleServices
    mock = await startMock([], mock.port)
    await first.rpc.manage({ v: 2, method: 'scanServices' })
    const staleAfterRestart = (await summaryOf(first, old)).staleServices
    // The contract changes, and the first failed call happens while no host is connected.
    await stopMock(mock)
    mock = await startMock(['--contract', '2'], mock.port)
    void first.ctx.wattCodeRuntime.execute(first.sessionId, `await asyncio.sleep(2)\ntry:\n    ${ASK}\nexcept svc.ToolError as error:\n    lost = str(error)`, new AbortController().signal, 2048).catch(() => undefined)
    await settle(700)
    await first.ctx.fiber.dispose()
    await settle(4000)
    const h = await boot('f62-notify', [
      exec('c2', 'show_to_llm(lost, size=600)'),
      done('d2'),
      exec('c3', ASK),
      done('d3'),
      exec('c4', ASK),
      done('d4'),
    ], [], false)
    await send(h, 'what happened')
    const lostFailure = toolTexts(h).at(-1)
    const afterLost = { digest: (await services(h))[0].scan.digest, stale: (await summaryOf(h, old)).staleServices }
    await send(h, 'again')
    const digestAfter = await until(async () => {
      const scan = (await services(h))[0].scan
      return scan.digest !== digestBefore ? scan.digest : null
    }, 'the rescan after the second failure')
    const afterSecond = { stale: (await summaryOf(h, old)).staleServices }
    // The service becomes one whose function list cannot be generated.
    await stopMock(mock)
    mock = await startMock(['--variant', 'conflict'], mock.port)
    await send(h, 'broken')
    const brokenScan = await until(async () => {
      const scan = (await services(h))[0].scan
      return scan.ok === false ? scan : null
    }, 'the rescan of the broken contract')
    const result = {
      digestBefore,
      scanWhileDown,
      staleWhileDown,
      staleAfterRestart,
      lostFailure,
      afterLost,
      digestAfter,
      afterSecond,
      tools: toolTexts(h),
      brokenScan,
      afterBroken: await summaryOf(h, old),
    }
    return finish(h, result)
  },
  // --- F6.3 (service-background-calls) ---------------------------------------

  /** F6.3 AC-1: a background call does not hold the cell, keeps its types, and outlives the cell and the turn. */
  async bg() {
    const log = join(temp('f63-log-'), 'requests.log')
    const mock = await startMock(['--delay', '3', '--log', log])
    const h = await boot('f63-bg', [
      exec('c1', [
        IMPORTS,
        't0 = time.monotonic()',
        'call = svc_bg(ask(AskRequest(question="bg")), purpose="one slow question")',
        'show_to_llm([time.monotonic() - t0 < 1, call.done(), type(call).__module__ + "." + type(call).__name__, call.id, call.purpose], size=400)',
      ].join('\n')),
      exec('c2', [
        'async def three():',
        '    return await asyncio.gather(*[ask(AskRequest(question=str(i))) for i in range(3)])',
        't3 = time.monotonic()',
        'trio = svc_bg(three(), purpose="three at once")',
        'failing = svc_bg(fail(FailRequest(reason="why")), purpose="a failing call")',
      ].join('\n')),
      wait('w1'),
      exec('c3', 'r = call.result()\nshow_to_llm([call.done(), isinstance(r, Answer), isinstance(r.citations[0], Citation), r.text], size=400)'),
      exec('c4', 'texts = [x.text for x in trio.result()]\nshow_to_llm([texts, time.monotonic() - t3 < 5], size=400)'),
      exec('c5', 'failing.result()'),
      exec('c6', 'await fail(FailRequest(reason="why"))'),
      exec('c7', 'after_complete = svc_bg(ask(AskRequest(question="after complete")), purpose="outlives complete")'),
      done('d1'),
      exec('c8', 'show_to_llm(after_complete.result().text, size=200)'),
      exec('c9', 'after_cancel = svc_bg(ask(AskRequest(question="after cancel")), purpose="outlives a cancel")'),
      exec('c10', 'time.sleep(60)'),
      exec('c11', 'show_to_llm(after_cancel.result().text, size=200)'),
      exec('c12', [
        'async def late():',
        '    await asyncio.sleep(2)',
        '    return await ask(AskRequest(question="never sent"))',
        'lost = svc_bg(late(), purpose="dies with the runtime")',
        'show_to_llm(lost.id, size=64)',
      ].join('\n')),
      done('d2'),
      done('spare'),
    ], [['reader', mock.url]])
    const old = h.runtimeId
    h.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'task' }], source: { kind: 'user' } }))
    // c10 sleeps for a minute: the user cancels the turn while it runs.
    await until(() => h.adapter.normal.length >= 12, 'the sleeping cell', 40000)
    await settle(700)
    h.agent.cancel({ kind: 'user' })
    await idleAt(h, 15, 30000)
    const calls = () => readFileSync(log, 'utf8').split('\n').filter(line => line === 'POST tools/call').length
    const before = { calls: calls(), notices: noticeEvents(h).length }
    await freshRuntime(h, old)
    await settle(4500)
    const result = {
      tools: toolResults(h),
      wake: firstSeen(h),
      before,
      after: { calls: calls(), notices: noticeEvents(h).length },
      oldRuntime: (await summaryOf(h, old)).state,
      notices: noticeEvents(h),
    }
    return finish(h, result)
  },

  /** F6.3 AC-1 (R11, R13, R14): the direct limit, and time limits on background jobs. */
  async limit() {
    const log = join(temp('f63-log-'), 'requests.log')
    const mock = await startMock(['--delay', '5', '--log', log])
    const requests = () => readFileSync(log, 'utf8').split('\n').filter(line => line !== '')
    let afterLimit
    const h = await boot('f63-limit', [
      // The test configuration: the 60 second constant is shortened inside this runtime.
      exec('c1', `${IMPORTS}\nimport service_client\nservice_client.DIRECT_CALL_LIMIT_SECONDS = 2`),
      exec('c2', 't = time.monotonic()\ntry:\n    await ask(AskRequest(question="too slow"))\nfinally:\n    took = time.monotonic() - t'),
      () => { afterLimit = requests(); return exec('c3', 'show_to_llm(1.5 < took < 3.5, size=16)\ncall = svc_bg(ask(AskRequest(question="in the background")), purpose="the same slow call")') },
      wait('w1'),
      exec('c4', 'show_to_llm(call.result().text, size=200)'),
      exec('c5', 'await asyncio.wait_for(ask(AskRequest(question="bounded")), 1)'),
      exec('c6', [
        'limited = svc_bg(ask(AskRequest(question="limited")), purpose="a call with a limit", timeout=2)',
        'job = sh_bg("echo a; echo $$ > shell.pid; sleep 30 & echo $! > child.pid; wait; echo b", purpose="a job with a limit", timeout=2)',
        'show_to_llm([limited.id, job.id], size=200)',
      ].join('\n')),
      wait('w2'),
      exec('c7', 'time.sleep(1.5)\nshow_to_llm([type(limited.exception()).__name__, job.returncode < 0, job.stdout], size=200)'),
      done('d1'),
      done('spare'),
    ], [['reader', mock.url]])
    await send(h, 'task')
    await idleAt(h, 10, 60000)
    await settle(1500)
    const alive = ['shell.pid', 'child.pid'].map((name) => {
      try { process.kill(Number(readFileSync(join(h.cwd, name), 'utf8').trim()), 0); return true } catch { return false }
    })
    const result = { tools: toolResults(h), afterLimit, wake: firstSeen(h), alive, notices: noticeEvents(h) }
    return finish(h, result)
  },

  /** F6.3 AC-2: one notice per ended call, none for a cancelled one, and wait never waits for nothing. */
  async notice() {
    const mock = await startMock(['--delay', '1'])
    const STUBBORN = [
      'async def stubborn():',
      '    try:',
      '        await asyncio.sleep(60)',
      '    except asyncio.CancelledError:',
      '        await asyncio.sleep(2)',
    ].join('\n')
    const h = await boot('f63-notice', [
      exec('c1', `${IMPORTS}\nimport concurrent.futures\na = svc_bg(ask(AskRequest(question="a")), purpose="alone")\nshow_to_llm([a.id, jobs() == [a]], size=200)`),
      wait('w1'),
      // b ends while the next cell is still running: its notice comes with the following step.
      exec('c2', 'b = svc_bg(ask(AskRequest(question="b")), purpose="ends during a cell")\nshow_to_llm(b.id, size=64)'),
      exec('c3', 'time.sleep(3)\nshow_to_llm("slept", size=16)'),
      exec('c4', [
        STUBBORN,
        'c = svc_bg(stubborn(), purpose="swallows the first cancel")',
        'time.sleep(0.3)',
        'returned = c.cancel()',
        'try:',
        '    c.result()',
        'except concurrent.futures.CancelledError as error:',
        '    raised = type(error).__module__ + "." + type(error).__name__',
        'show_to_llm([c.id, returned, c.done(), c.cancelled(), raised, jobs() == [c]], size=400)',
      ].join('\n')),
      wait('w2'),
      exec('c5', 'time.sleep(2.5)\nshow_to_llm(jobs(), size=200)'),
      exec('c6', 'd = svc_bg(ask(AskRequest(question="d")), purpose="cancelled at once")\nd.cancel()\ntime.sleep(0.5)\nshow_to_llm([d.id, d.cancelled(), jobs()], size=200)'),
      exec('c7', [
        'j = sh_bg("sleep 30", purpose="a command")',
        'e = svc_bg(asyncio.sleep(30), purpose="a call")',
        'k = sh_bg("sleep 30", purpose="another command")',
        'show_to_llm([j.id, e.id, k.id, jobs() == [j, e, k]], size=400)',
        'j.kill(); e.cancel(); k.kill()',
      ].join('\n')),
      done('d1'),
      done('spare'),
    ], [['reader', mock.url]])
    await send(h, 'task')
    await idleAt(h, 10, 60000)
    await settle(1500)
    const result = { tools: toolResults(h), wake: firstSeen(h), notices: noticeEvents(h), requests: h.adapter.normal.length }
    return finish(h, result)
  },

  /** F6.3 AC-2 (R15): the third notice, and who stopped a job first decides the sentence. */
  async timeouts() {
    const mock = await startMock(['--delay', '5'])
    const stopFromPanel = async (jobId) => h.rpc.manage({ v: 2, method: 'stopJob', runtimeId: h.runtimeId, jobId })
    const idOf = index => toolResults(h)[index].split(' ').at(-1)
    const h = await boot('f63-timeouts', [
      exec('c1', `${IMPORTS}\nm = svc_bg(asyncio.sleep(60), purpose="a call that times out", timeout=1)\nshow_to_llm(m.id, size=64)`),
      wait('w1'),
      exec('c2', 'n = sh_bg("sleep 60", purpose="a job that times out", timeout=1)\nshow_to_llm(n.id, size=64)'),
      wait('w2'),
      exec('c3', [
        'async def own():',
        '    return await asyncio.wait_for(ask(AskRequest(question="slow")), 1)',
        'f = svc_bg(own(), purpose="its own shorter timeout", timeout=10)',
        'show_to_llm(f.id, size=64)',
      ].join('\n')),
      wait('w3'),
      exec('c4', [
        'g = svc_bg(asyncio.sleep(60), purpose="cancelled before its limit", timeout=10)',
        'q = sh_bg("sleep 60", purpose="killed before its limit", timeout=10)',
        'time.sleep(1)',
        'g.cancel(); q.kill()',
        'time.sleep(0.5)',
        'show_to_llm([g.id, q.id, type(f.exception()).__name__, jobs()], size=400)',
      ].join('\n')),
      exec('c5', 'p = svc_bg(asyncio.sleep(60), purpose="stopped from the panel", timeout=10)\nshow_to_llm(p.id, size=64)'),
      wait('w4'),
      exec('c6', 's = sh_bg("sleep 60", purpose="stopped from the panel", timeout=10)\nshow_to_llm(s.id, size=64)'),
      wait('w5'),
      done('d1'),
      done('spare'),
    ], [['reader', mock.url]])
    h.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'task' }], source: { kind: 'user' } }))
    // The turn ends at w4 with p running: the user stops it one second in.
    await idleAt(h, 9, 60000)
    await settle(1000)
    const stopP = await stopFromPanel(idOf(7))
    await idleAt(h, 11, 30000)
    await settle(1000)
    const stopS = await stopFromPanel(idOf(9))
    await idleAt(h, 12, 30000)
    await settle(1500)
    const result = { tools: toolResults(h), wake: firstSeen(h), notices: noticeEvents(h), stops: [stopP.ok, stopS.ok] }
    return finish(h, result)
  },

  /** F6.3 AC-2: a call that ends while no host runs is announced once after the restart. */
  async bgrestart() {
    const mock = await startMock(['--delay', '2'])
    const first = await boot('f63-restart', [
      exec('c1', `${IMPORTS}\ncall = svc_bg(ask(AskRequest(question="over a restart")), purpose="spans a restart")\nshow_to_llm(call.id, size=64)`),
      wait('w1'),
    ], [['reader', mock.url]])
    await send(first, 'task')
    const callId = toolResults(first)[0].split(' ').at(-1)
    await first.ctx.fiber.dispose()
    await settle(3500)
    const h = await boot('f63-restart', [
      exec('c2', 'show_to_llm(call.result().text, size=200)'),
      done('d1'),
      done('spare'),
    ], [], false)
    await idleAt(h, 2, 30000)
    // Another reconnect must not deliver it again.
    await h.ctx.wattCodeRuntime.manager.connectBound()
    await settle(1000)
    const result = { callId, tools: toolResults(h), wake: firstSeen(h), notices: noticeEvents(h), requests: h.adapter.normal.length }
    return finish(h, result)
  },

  /** F6.3 AC-3 without a browser: what the panel lists, its stop, and the job history. */
  async bgpanel() {
    const mock = await startMock(['--delay', '60'])
    const jobsOf = async () => (await summaryOf(h, h.runtimeId)).jobs
    const stop = jobId => h.rpc.manage({ v: 2, method: 'stopJob', runtimeId: h.runtimeId, jobId })
    const h = await boot('f63-panel', [
      exec('c1', `${IMPORTS}\nplain = svc_bg(ask(AskRequest(question="q")), purpose="read the design notes")\nshow_to_llm(plain.id, size=64)`),
      wait('w1'),
      exec('c2', 'show_to_llm([plain.cancelled(), jobs()], size=200)'),
      exec('c3', [
        'async def keeps():',
        '    try:',
        '        await ask(AskRequest(question="q"))',
        '    except asyncio.CancelledError:',
        '        return "kept"',
        'kept = svc_bg(keeps(), purpose="returns a value when stopped")',
        'show_to_llm(kept.id, size=64)',
      ].join('\n')),
      wait('w2'),
      exec('c4', 'show_to_llm([kept.cancelled(), kept.result()], size=200)'),
      exec('c5', [
        'async def stubborn():',
        '    try:',
        '        await asyncio.sleep(60)',
        '    except asyncio.CancelledError:',
        '        await asyncio.sleep(4)',
        'slow = svc_bg(stubborn(), purpose="slow to cancel")',
        'time.sleep(0.3)',
        'slow.cancel()',
        'time.sleep(2)',
      ].join('\n')),
      done('d1'),
      done('spare'),
    ], [['reader', mock.url]])
    // Cells ending, jobs ending and panel stops are job-list changes: no session's selection is invalidated by them.
    let jobsChanges = 0
    const selectionChanges: (string | null)[] = []
    const unsubscribeJobs = h.ctx.wattCodeRuntime.manager.subscribeJobs(() => { jobsChanges += 1 })
    const unsubscribe = h.ctx.wattCodeRuntime.manager.subscribeSelection((sessionId) => { selectionChanges.push(sessionId) })
    h.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'task' }], source: { kind: 'user' } }))
    await idleAt(h, 2, 30000)
    const listedPlain = await jobsOf()
    const stopPlain = await stop(listedPlain[0].id)
    // The stop wakes the agent, which goes on to start the next call: only this one must be gone.
    await until(async () => !(await jobsOf()).some(job => job.id === listedPlain[0].id), 'the stopped call to leave the list')
    await idleAt(h, 5, 30000)
    const listedKept = await jobsOf()
    const stopKept = await stop(listedKept[0].id)
    // c5 cancels a call that takes four more seconds to end: the panel shows it as cancelling.
    const cancelling = await until(async () => (await jobsOf()).find(job => job.kind === 'call' && job.cancelling), 'the cancelling call', 30000)
    const unknown = await stop(listedPlain[0].id)
    await idleAt(h, 8, 30000)
    await until(async () => (await jobsOf()).length === 0, 'the cancelling call to end', 10000)
    unsubscribe()
    unsubscribeJobs()
    const history = await h.rpc.manage({ v: 2, method: 'jobHistory', runtimeId: h.runtimeId, cursor: null })
    const result = {
      tools: toolResults(h),
      wake: firstSeen(h),
      listedPlain,
      listedKept,
      cancelling,
      jobsChanges,
      selectionChanges,
      stops: [stopPlain, stopKept, unknown],
      history: history.value.jobs,
      notices: noticeEvents(h),
    }
    return finish(h, result)
  },

  /** F6.3 AC-4: nothing of a call reaches the notices or the logs; the model-visible texts are fixed. */
  async bgsecret() {
    const SECRET = 'f63-secret-sentinel-9e2b'
    // Built in the cell, so the literal is in no request unless something leaks it.
    const REQUEST = '"f63-request-" + "sentinel-4c7d"'
    const mock = await startMock(['--delay', '1', '--secret', SECRET])
    const h = await boot('f63-secret', [
      exec('c1', [
        IMPORTS,
        `returned = svc_bg(ask(AskRequest(question=${REQUEST})), purpose="returns")`,
        `raised = svc_bg(fail(FailRequest(reason=${REQUEST})), purpose="raises")`,
        `cancelled = svc_bg(ask(AskRequest(question=${REQUEST})), purpose="cancelled by the model")`,
        'async def lingers():',
        `    await ask(AskRequest(question=${REQUEST}))`,
        '    await asyncio.sleep(60)',
        'stopped = svc_bg(lingers(), purpose="stopped by the user")',
        'limited = svc_bg(lingers(), purpose="times out", timeout=2)',
        'async def shows():',
        '    show_to_llm("from the coroutine", size=64)',
        'shown = svc_bg(shows(), purpose="shows")',
        'time.sleep(0.3)',
        'cancelled.cancel()',
        'show_to_llm([returned.id, raised.id, cancelled.id, stopped.id, limited.id, shown.id], size=600)',
      ].join('\n')),
      wait('w1'),
      exec('c2', 'time.sleep(2.5)\nquiet = returned.result()\nshow_to_llm(type(quiet).__name__, size=64)'),
      wait('w2'),
      done('d1'),
      done('spare'),
      done('spare2'),
    ], [['reader', mock.url]])
    h.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'task' }], source: { kind: 'user' } }))
    await idleAt(h, 4, 60000)
    const ids = toolResults(h)[0].match(/jb1_[0-9a-f-]{36}/g)
    const stop = await h.rpc.manage({ v: 2, method: 'stopJob', runtimeId: h.runtimeId, jobId: ids[3] })
    await idleAt(h, 5, 30000)
    await settle(1500)
    const runtimeDir = dirname((await summaryOf(h, h.runtimeId)).commandsLogPath)
    const files = readdirSync(runtimeDir).filter(name => statSync(join(runtimeDir, name)).isFile())
    const logged = Object.fromEntries(files.map(name => [name, readFileSync(join(runtimeDir, name), 'utf8')]))
    const everything = JSON.stringify(h.adapter.normal.map(request => request.messages)) + JSON.stringify(h.session.snapshotEvents())
    const request = h.adapter.normal[0]
    const result = {
      ids,
      stop: stop.ok,
      tools: toolResults(h),
      notices: noticeEvents(h),
      secretInRequests: everything.includes(SECRET),
      requestSecretInRequests: everything.includes('f63-request-sentinel-4c7d'),
      secretInLogs: files.filter(name => logged[name].includes(SECRET) || logged[name].includes('f63-request-sentinel-4c7d')),
      files,
      commandsLog: logged['commands.log'].split('\n').filter(line => line !== ''),
      index: logged['jobs.jsonl'].split('\n').filter(line => line !== '').map(line => JSON.parse(line)),
      toolNames: request.tools.map(tool => tool.name).sort(),
      waitDescription: request.tools.find(tool => tool.name === 'wait').description,
      system: request.messages.filter(message => message.role === 'system').map(textOf).join('\n'),
    }
    return finish(h, result)
  },
}

// F6.5: the semantic service. The Python side starts it (and the scripted
// provider behind it) and passes where they are; see test_f65_target_dsh.py.
const semantic = { url: process.env.F65_URL, pid: Number(process.env.F65_PID), root: process.env.F65_ROOT }
const SEMANTIC_IMPORTS = 'import asyncio, time\nfrom svc.semantic import ask, AskRequest, File, Section, Answer, Citation'
const requestFacts = (h) => {
  const request = h.adapter.normal[0]
  return {
    toolNames: request.tools.map(tool => tool.name).sort(),
    system: request.messages.filter(message => message.role === 'system').map(textOf).join('\n'),
  }
}

Object.assign(scenarios, {
  /** F6.5 AC-1 and AC-6: register, ask with citations, sections, errors, then a stopped service. */
  async semantic() {
    const two = `[File(path=${JSON.stringify(join(semantic.root, 'notes of monday.txt'))}), File(path=${JSON.stringify(join(semantic.root, 'later.log'))})]`
    const long = JSON.stringify(join(semantic.root, 'sections.txt'))
    const cited = 'lambda r: [(c.path.rsplit("/", 1)[1], c.line_start, c.line_end) for c in r.citations]'
    const h = await boot('f65-semantic', [
      exec('c1', [
        SEMANTIC_IMPORTS,
        `cited = ${cited}`,
        `r = await ask(AskRequest(question="Which fixes were tried for test_parse_date?", files=${two}))`,
        'show_to_llm([isinstance(r, Answer), isinstance(r.citations[0], Citation), r.status, r.answer, cited(r), r.gaps], size=600)',
      ].join('\n')),
      // Every cited range, read back with read_file, holds the evidence.
      exec('c2', 'show_to_llm(["patch" in read_file(c.path, offset=c.line_start, limit=c.line_end - c.line_start + 1) for c in r.citations], size=200)'),
      exec('c3', 'show_to_llm(svc.help("semantic.ask", detail=True), size=6000)'),
      exec('c4', `n = await ask(AskRequest(question="Who approved the release?", files=${two}))\nshow_to_llm([n.status, n.answer, n.citations], size=200)`),
      exec('c5', [
        `s = await ask(AskRequest(question="Which fixes were tried for test_parse_date?", files=[File(path=${long}, sections=[Section(line_start=101, line_end=200)])]))`,
        'first = s.citations[0]',
        `again = await ask(AskRequest(question="Which fixes were tried for test_parse_date?", files=[File(path=${long}, sections=[Section(line_start=first.line_start, line_end=first.line_end)])]))`,
        `outside = await ask(AskRequest(question="Which fixes were tried for test_parse_date?", files=[File(path=${long}, sections=[Section(line_start=120, line_end=180)])]))`,
        'show_to_llm([s.status, cited(s), cited(again), outside.status, outside.answer], size=600)',
      ].join('\n')),
      exec('c6', 'await ask(AskRequest(question="q", files=[File(path="notes.txt")]))'),
      done('d1'),
      exec('c7', `await ask(AskRequest(question="q", files=${two}))`),
      done('d2'),
      exec('c8', 'from svc.semantic import ask'),
      done('d3'),
    ], [['semantic', semantic.url]])
    await send(h, 'task')
    // The service stops: a call from the runtime that has it fails, a new runtime cannot import it.
    process.kill(semantic.pid, 'SIGTERM')
    await settle(1500)
    await send(h, 'again')
    const rescanned = await h.rpc.manage({ v: 2, method: 'scanServices' })
    h.runtimeId = await freshRuntime(h, h.runtimeId)
    await send(h, 'once more')
    const result = { added: h.added, tools: toolTexts(h), rescanned: rescanned.value.services, ...requestFacts(h) }
    return finish(h, result)
  },

  /** F6.5 AC-3: the caller's cancel, the 60 second limit, a background call with and without a timeout. */
  async semanticcancel() {
    const big = JSON.stringify(join(semantic.root, 'big.txt'))
    const one = `ask(AskRequest(question="What is the needle value?", files=[File(path=${big})]))`
    const h = await boot('f65-cancel', [
      exec('c1', [
        SEMANTIC_IMPORTS,
        't = time.monotonic()',
        'try:',
        `    await asyncio.wait_for(${one}, 2)`,
        'except TimeoutError:',
        '    show_to_llm(["wait_for", round(time.monotonic() - t)], size=64)',
      ].join('\n')),
      exec('c2', 'time.sleep(8)\nshow_to_llm("waited", size=16)'),
      // The test configuration: the 60 second constant is shortened inside this runtime.
      exec('c3', `import service_client\nservice_client.DIRECT_CALL_LIMIT_SECONDS = 2\nawait ${one}`),
      exec('c4', `time.sleep(8)\nlimited = svc_bg(${one}, purpose="a read with a limit", timeout=2)\nshow_to_llm(limited.id, size=64)`),
      wait('w1'),
      // Longer than the direct limit, no timeout: the service has no limit of its own.
      exec('c5', `time.sleep(8)\nt = time.monotonic()\nfree = svc_bg(${one}, purpose="a read without a limit")\nshow_to_llm(free.id, size=64)`),
      wait('w2'),
      exec('c6', 'r = free.result()\nshow_to_llm([type(limited.exception()).__name__, r.status, r.answer, time.monotonic() - t > 2], size=200)'),
      done('d1'),
      done('spare'),
    ], [['semantic', semantic.url]])
    await send(h, 'task')
    await idleAt(h, 9, 120000)
    const result = { tools: toolResults(h), notices: noticeEvents(h) }
    return finish(h, result)
  },

  /** F6.5 AC-4, the runtime's side: nothing of the service's credential is on this side of it. */
  async semanticsecret() {
    const SECRET = process.env.F65_SECRET
    const file = JSON.stringify(join(semantic.root, 'plain.txt'))
    const big = JSON.stringify(join(semantic.root, 'big.txt'))
    const h = await boot('f65-secret', [
      exec('c1', [
        SEMANTIC_IMPORTS,
        'import os, sys, json',
        `r = await ask(AskRequest(question="What is the needle value?", files=[File(path=${file})]))`,
        'show_to_llm([r.model_dump(), sorted(os.environ), sys.argv], size=6000)',
      ].join('\n')),
      exec('c2', 'await ask(AskRequest(question="q", files=[File(path="notes.txt")]))'),
      exec('c3', `try:\n    await asyncio.wait_for(ask(AskRequest(question="What is the needle value?", files=[File(path=${big})])), 1)\nexcept TimeoutError:\n    show_to_llm("cancelled", size=16)`),
      exec('c4', 'show_to_llm([json.dumps(dict(os.environ)), open("/proc/self/cmdline").read() if os.path.exists("/proc/self/cmdline") else " ".join(sys.orig_argv)], size=20000)'),
      done('d1'),
    ], [['semantic', semantic.url]])
    await send(h, 'task')
    await settle(1000)
    const runtimeDir = dirname((await summaryOf(h, h.runtimeId)).commandsLogPath)
    const files = readdirSync(runtimeDir).filter(name => statSync(join(runtimeDir, name)).isFile())
    const logged = Object.fromEntries(files.map(name => [name, readFileSync(join(runtimeDir, name), 'utf8')]))
    const manifest = readFileSync(manifestOf(h.runtimeId), 'utf8')
    const everything = JSON.stringify(h.adapter.normal.map(request => request.messages)) + JSON.stringify(h.session.snapshotEvents())
    const result = {
      tools: toolTexts(h),
      files,
      secretIn: [
        ...files.filter(name => logged[name].includes(SECRET)),
        ...(manifest.includes(SECRET) ? ['manifest'] : []),
        ...(everything.includes(SECRET) ? ['session'] : []),
        ...(JSON.stringify(await services(h)).includes(SECRET) ? ['services'] : []),
      ],
    }
    return finish(h, result)
  },

  /** F6.5 pre-verification 3 (run by hand against a real service): how long ask takes from a cell. */
  async semantictiming() {
    const files = JSON.parse(process.env.F65_FILES)
    const question = process.env.F65_QUESTION
    const cells = files.flatMap((path, index) => [0, 1, 2].map(turn => exec(`t${String(index)}${String(turn)}`, [
      't = time.monotonic()',
      `r = await ask(AskRequest(question=${JSON.stringify(question)}, files=[File(path=${JSON.stringify(path)})]))`,
      `show_to_llm([${JSON.stringify(path.split('/').at(-1))}, round(time.monotonic() - t, 1), r.status, len(r.citations), r.gaps], size=600)`,
    ].join('\n'))))
    const h = await boot('f65-timing', [
      exec('c0', `${SEMANTIC_IMPORTS}\nimport service_client\nservice_client.DIRECT_CALL_LIMIT_SECONDS = 900`),
      ...cells,
      done('d1'),
    ], [['semantic', semantic.url]])
    await send(h, 'task')
    return finish(h, { tools: toolTexts(h) })
  },
})

// --- service-relay ---------------------------------------------------------

const { relaySocketPath } = await import(pathToFileURL(join(dist, 'service-relay.js')).href)
const { credentialKeyOf } = await import(pathToFileURL(join(dist, 'runtime-protocol.js')).href)
const net = await import('node:net')
const AUTH = process.env.SR_SECRET ?? 'Bearer SENTINEL-service-relay'
const addWith = (h, name, url, headers) => h.rpc.manage({ v: 2, method: 'addService', defaultOn: true, name, url, headers })
const relayPath = () => relaySocketPath('/opt/wc', realpathSync(home))

/** Every control frame the host writes to a runtime socket, from now on (frames start with {"v":7). */
function recordFrames() {
  const frames = []
  const write = net.Socket.prototype.write
  net.Socket.prototype.write = function (chunk, ...rest) {
    const text = typeof chunk === 'string' ? chunk : Buffer.isBuffer(chunk) ? chunk.toString('utf8') : ''
    if (text.startsWith('{"v":7')) frames.push(text)
    return write.call(this, chunk, ...rest)
  }
  return frames
}

/** The places of AC-2 that contain `needle`; the same check runs on a planted copy, which it must flag. */
function leaks(needle, places) {
  return Object.entries(places).filter(([, text]) => text.includes(needle)).map(([place]) => place)
}

/** Every regular file under a directory, as text, by relative path. */
function filesUnder(root) {
  const out = {}
  const walk = (dir) => {
    for (const name of readdirSync(dir)) {
      const path = join(dir, name)
      const info = statSync(path)
      if (info.isDirectory()) walk(path)
      else if (info.isFile()) out[path.slice(root.length + 1)] = readFileSync(path, 'utf8')
    }
  }
  walk(root)
  return out
}

/** A TCP pass-through in front of a service that records when each incoming connection closed. */
async function closeWatcher(url) {
  const target = new URL(url)
  const closes = []
  const server = net.createServer((client) => {
    const upstream = net.connect(Number(target.port), target.hostname)
    client.pipe(upstream)
    upstream.pipe(client)
    client.on('close', () => { closes.push(Date.now()); upstream.destroy() })
    upstream.on('error', () => { client.destroy() })
    client.on('error', () => { upstream.destroy() })
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  return { url: `http://127.0.0.1:${String(server.address().port)}${target.pathname}`, closes, close: () => server.close() }
}

Object.assign(scenarios, {
  /** service-relay AC-1, AC-2 and the four relay errors of AC-3 on a live runtime. */
  async relayauth() {
    const log = join(realpathSync(home), 'requests.jsonl')
    const locked = await startMock(['--require-auth', AUTH, '--log-requests', log])
    const plain = await startMock([])
    const frames = recordFrames()
    const h = await boot('sr-auth', [
      exec('c1', [
        IMPORTS,
        'from svc.plain import ask as plain_ask, AskRequest as PlainRequest',
        'a = await ask(AskRequest(question="q"))',
        'p = await plain_ask(PlainRequest(question="q"))',
        'show_to_llm([a.text, p.text], size=400)',
      ].join('\n')),
      exec('c2', 'await fail(FailRequest(reason="why"))'),
      exec('c3', 'import os, sys, json\nshow_to_llm([json.dumps(dict(os.environ)), sys.orig_argv, SESSION_ID], size=20000)'),
      done('d1'),
      exec('c4', 'await ask(AskRequest(question="q"))'),
      done('d2'),
      exec('c5', 'await ask(AskRequest(question="q"))'),
      done('d3'),
      exec('c6', 'await ask(AskRequest(question="q"))'),
      done('d4'),
      exec('c7', 'await plain_ask(PlainRequest(question="q"))'),
      done('d5'),
    ], [], false)
    const replies = {}
    // AC-1: without the header the scan fails with the service's own words.
    replies.withoutHeader = await addWith(h, 'reader', locked.url, [])
    await h.rpc.manage({ v: 2, method: 'removeService', name: 'reader' })
    replies.withHeader = await addWith(h, 'reader', locked.url, [{ name: 'Authorization', value: AUTH }])
    replies.plain = await addWith(h, 'plain', plain.url, [])
    h.runtimeId = await freshRuntime(h, null)
    await send(h, 'task')
    const first = toolTexts(h)
    // Missing: the record is gone from the store.
    const registration = (await services(h)).find(item => item.name === 'reader')
    await h.ctx.credentials.deleteRecord(credentialKeyOf(registration.registrationId))
    replies.missingListing = await services(h)
    await send(h, 'missing')
    // Not registered, then registered again under the same name.
    await h.rpc.manage({ v: 2, method: 'removeService', name: 'reader' })
    await send(h, 'removed')
    replies.again = await addWith(h, 'reader', locked.url, [{ name: 'Authorization', value: AUTH }])
    await send(h, 'again')
    // Unreachable: the plain service is gone.
    await stopMock(plain)
    await send(h, 'unreachable')
    const runtimeDir = dirname((await summaryOf(h, h.runtimeId)).commandsLogPath)
    const requests = readFileSync(log, 'utf8').trim().split('\n').map(line => JSON.parse(line))
    const places = {
      ...Object.fromEntries(Object.entries(filesUnder(runtimeDir)).map(([name, text]) => [`runtime:${name}`, text])),
      ...Object.fromEntries(Object.entries(filesUnder(serviceRoot())).map(([name, text]) => [`services:${name}`, text])),
      frames: frames.join('\n'),
      tools: JSON.stringify(toolTexts(h)),
      session: JSON.stringify(h.session.snapshotEvents()),
      model: JSON.stringify(h.adapter.normal.map(request => request.messages)),
      panel: JSON.stringify(replies),
      listing: JSON.stringify(await services(h)),
    }
    const manifestName = Object.keys(places).find(name => name.startsWith('services:manifests/'))
    const result = {
      first,
      tools: toolTexts(h),
      replies,
      requests: requests.map(item => ({ headers: Object.keys(item.headers).sort(), host: item.headers.host, authorization: item.headers.authorization === AUTH, session: item.headers['x-watt-session-id'] ?? null, method: item.headers['mcp-method'] ?? null })),
      leaks: leaks(AUTH, places),
      // The rejection test of AC-2 itself: a manifest carrying the header must be flagged.
      plantedLeaks: leaks(AUTH, { [manifestName]: `${places[manifestName]}${JSON.stringify({ headers: { Authorization: AUTH } })}` }),
      checkedPlaces: Object.keys(places).length,
      framesSeen: frames.length,
      sessionId: h.sessionId,
    }
    return finish(h, result)
  },

  /** service-relay AC-4: SESSION_ID is the session id, twice; the code shown is the code written. */
  async relaysession() {
    const cells = [
      'show_to_llm(SESSION_ID, size=100)',
      'x = SESSION_ID\nshow_to_llm([x == SESSION_ID, type(SESSION_ID).__name__, SESSION_ID], size=200)',
    ]
    const h = await boot('sr-session-7d1e', [exec('c1', cells[0]), exec('c2', cells[1]), done('d1')])
    await send(h, 'task')
    // Every `code` argument of the logged tool calls (arguments may be stored as a JSON string).
    const codesIn = (value) => {
      if (typeof value === 'string') {
        try { return codesIn(JSON.parse(value)) } catch { return [] }
      }
      if (Array.isArray(value)) return value.flatMap(codesIn)
      if (value === null || typeof value !== 'object') return []
      return [...(typeof value.code === 'string' ? [value.code] : []), ...Object.values(value).flatMap(codesIn)]
    }
    const calls = h.session.snapshotEvents().filter(event => event.type === 'tool/call')
    return finish(h, { tools: toolTexts(h), sessionId: h.sessionId, cells, codes: calls.flatMap(event => codesIn(event.data)), calls: calls.length })
  },

  /** service-relay AC-5: the relay socket under /opt/wc, an impostor replaced, gone after the host, a killed host's leftover replaced. */
  async relaysocket() {
    const path = relayPath()
    const impostor = net.createServer(socket => socket.end('impostor'))
    await new Promise(resolve => impostor.listen(path, resolve))
    const mock = await startMock([])
    let h = await boot('sr-socket', [], [['reader', mock.url]], false)
    const info = statSync(path)
    const root = statSync('/opt/wc')
    const result = {
      path,
      isSocket: info.isSocket(),
      ownerIsUs: info.uid === process.getuid(),
      rootMode: (root.mode & 0o777).toString(8),
      rootOwnerIsUs: root.uid === process.getuid(),
      scanThroughImpostorPath: h.added[0].value.services[0].scan,
    }
    await finish(h, null)
    result.goneAfterHost = !existsSync(path)
    // A host killed with SIGKILL leaves its socket file; the next host replaces it.
    const killed = spawnSync(process.execPath, ['-e', `require('node:net').createServer().listen(${JSON.stringify(path)}, () => process.kill(process.pid, 'SIGKILL'))`])
    result.leftover = { signal: killed.signal, exists: existsSync(path) }
    // Same home: "reader" is still registered; a rescan goes through the new relay.
    h = await boot('sr-socket-2', [], [], false)
    result.scanAfterLeftover = (await h.rpc.manage({ v: 2, method: 'scanServices' })).value.services[0].scan
    await finish(h, null)
    result.goneAgain = !existsSync(path)
    // Last: closing a unix-socket server unlinks its path name, which by now nobody uses.
    impostor.close()
    return result
  },

  /** service-relay AC-3: a direct call cut by wait_for, and a background call stopped by the user, end the upstream connection within 2 s. */
  async relaycancel() {
    const mock = await startMock(['--delay', '30'])
    const watcher = await closeWatcher(mock.url)
    const h = await boot('sr-cancel', [
      exec('c1', [
        IMPORTS,
        'try:\n    await asyncio.wait_for(ask(AskRequest(question="q")), 1)\nexcept TimeoutError:\n    show_to_llm(["timeout", time.time()], size=100)',
        'call = svc_bg(ask(AskRequest(question="q")), purpose="a call the user stops")',
        'show_to_llm(call.id, size=100)',
      ].join('\n')),
      wait('w1'),
      done('d1'),
    ], [['reader', watcher.url]])
    const turn = send(h, 'task')
    const jobId = await until(async () => (await summaryOf(h, h.runtimeId))?.jobs?.[0]?.id, 'the background call')
    await settle(500)
    const connectionsBeforeStop = watcher.closes.length
    const stoppedAt = Date.now()
    await h.rpc.manage({ v: 2, method: 'stopJob', runtimeId: h.runtimeId, jobId })
    await until(() => watcher.closes.length > connectionsBeforeStop, 'the stopped call to close upstream', 5000)
    await turn
    const timeoutAt = Number(/(\d+\.\d+)\]$/.exec(toolTexts(h)[0].split('\n')[0])?.[1]) * 1000
    watcher.close()
    return finish(h, { tools: toolTexts(h), closes: watcher.closes, timeoutAt, stoppedAt })
  },

  /** service-relay AC-3: a gzip response with a 20 KB extra header, and a request body over 16 MB, through a real runtime. */
  async relaytransfer() {
    const log = join(realpathSync(home), 'requests.jsonl')
    const mock = await startMock(['--gzip', '--header-bytes', '20480', '--log-requests', log])
    const h = await boot('sr-transfer', [
      exec('c1', `${IMPORTS}\na = await ask(AskRequest(question="small"))\nshow_to_llm(a.text, size=100)`),
      exec('c2', 'q = "x" * (17 * 1024 * 1024)\nb = await ask(AskRequest(question=q))\nshow_to_llm([len(b.text), b.text == "answer to " + q], size=100)'),
      done('d1'),
    ], [['reader', mock.url]])
    await send(h, 'task')
    const requests = readFileSync(log, 'utf8').trim().split('\n').map(line => JSON.parse(line))
    const scan = (await services(h))[0].scan
    return finish(h, { tools: toolTexts(h), scan, sizes: requests.map(item => item.size) })
  },

  /** service-relay AC-3 (slow): a call the service answers only after 310 s of silence, through svc_bg. */
  async relayslow() {
    const mock = await startMock(['--delay', '310'])
    const h = await boot('sr-slow', [
      exec('c1', `${IMPORTS}\nt = time.monotonic()\ncall = svc_bg(ask(AskRequest(question="q")), purpose="a very slow call")`),
      wait('w1'),
      exec('c2', 'show_to_llm([call.result().text, round(time.monotonic() - t)], size=200)'),
      done('d1'),
      done('spare'),
    ], [['reader', mock.url]])
    await send(h, 'task')
    await idleAt(h, 4, 400000)
    return finish(h, { tools: toolResults(h) })
  },
})

const run = scenarios[scenario]
if (run === undefined) throw new Error(`unknown scenario ${scenario}`)
let out
try {
  out = await run()
} finally {
  for (const child of mocks) child.kill('SIGKILL')
  for (const dir of made) rmSync(dir, { recursive: true, force: true })
}
process.stdout.write(`${JSON.stringify(out)}\n`)
process.exit(0)
