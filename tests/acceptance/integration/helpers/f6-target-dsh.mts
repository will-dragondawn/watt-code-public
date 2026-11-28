// @ts-nocheck -- run by tsx inside a temp dir whose node_modules symlink the target
// DSH packages (f1_env.py builds it per run); the bare imports below do not resolve
// in this repository tree, so this helper is deliberately outside any tsc project.
/**
 * F6 target-DSH harness: the real watt-code preset and host plugins on the
 * target's packages, driven by its MockAdapter with scripted usage (the boot
 * plumbing is the F5 helper's, plus a selected runtime). The model window is
 * 10,000 tokens and the watermarks are 60% / 30% with keepCycles 1, so a reply
 * reporting 6,000 or more input swaps the old cycles out before the next
 * request. Scenarios:
 *
 *   lookup   three old markers swapped out; the file is current when the next
 *            request is made; that step's cell finds them with rg; the prompt
 *            example and read_file; a second swap; git status; the tool list
 *   repair   a deleted file, a new runtime, an unwritable path
 *   exit     swapped-out text reaches the model only through show_to_llm
 *   nofile   the prompt example before any swap; the runtime's public names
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
import { execFileSync } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync } from 'node:fs'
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
const { BASE_PROBE_INSTRUCTION } = await import(pathToFileURL(join(dist, 'swap-base-probe.js')).href)
const { SWAPPED_OUT_FILE, swappedOutHeader, renderSwappedOut } = await import(pathToFileURL(join(dist, 'swapped-out.js')).href)
const { SYSTEM_PROMPT } = await import(pathToFileURL(artifact).href)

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
      yield await child.agentPresets.register({ id: 'watt-code', plugins: [{ id: 'f6-agent', name: artifact, config: { python, oldHome } }] })
    },
  })
  // The session's directory is a git work tree, so `git status` can show what landed in it.
  const cwd = temp('f6-cwd-')
  execFileSync('git', ['init', '-q', cwd])
  const handle = await ctx.agents.create({
    sessionId: brandString(sessionId),
    agentOptions: { provider: 'mock', model },
    meta: { cwd },
    ...seed === undefined ? {} : { seed },
    setup: async (agentCtx) => { await ctx.agentPresets.mount(agentCtx, 'watt-code') },
  })
  // runtime-auto-create: the host creates and selects one for the new session.
  await ctx.wattCodeRuntime.awaitAutoPrepare(sessionId)
  return { ctx, adapter, agent: handle.agent, session: handle.agent.session, rpc: ctx.wattCodeRuntimeRpc, sessionId, cwd, runtimeId: ctx.wattCodeRuntime.boundRuntime(sessionId) }
}

async function send(h, text) {
  const idle = h.agent.whenIdle()
  h.agent.followup(createUserMessage({ content: [{ type: 'text', text }], source: { kind: 'user' } }))
  await idle
}
const settle = (ms = 300) => new Promise(resolve => setTimeout(resolve, ms))

const events = h => h.session.snapshotEvents()
const set = h => h.rpc.manage({ v: 2, method: 'setSwapSettings', settings: { v: 2, highPercent: 60, lowPercent: 30, keepCycles: 1 } })
/** An `execute_code` call with a scripted input usage. */
const exec = (input, id, code) => toolCallResponse(id, 'execute_code', { code }).map(chunk => chunk.type === 'usage' ? { type: 'usage', usage: { inputTokens: input, outputTokens: 5 } } : chunk)
const runtimeDir = id => join(realpathSync(home), 'watt-code-runtimes', id)
const fileOf = id => join(runtimeDir(id), SWAPPED_OUT_FILE)
const read = id => existsSync(fileOf(id)) ? readFileSync(fileOf(id), 'utf8') : null
const pruneSeqs = h => events(h).filter(event => event.type === 'compaction/prune').map(event => event.seq)
/** A tool result's blocks without the context line that opens an execute_code result (invariant 1). */
const CONTEXT_LINE = /^\[context at the start of this step: [\d,]+ \/ [\d,]+ tokens\]\n$/
const contextOf = content => content?.[0]?.type === 'text' && CONTEXT_LINE.test(content[0].text) ? content[0].text : null
const output = content => contextOf(content) === null ? content ?? [] : content.slice(1)
const toolTexts = request => request.messages.filter(message => message.role === 'tool').map(message => textOf({ content: output(message.content) }))
const lastToolText = request => toolTexts(request).at(-1) ?? ''
const turnEnds = h => events(h).filter(event => event.type === 'turn/end').map(event => event.data.reason.kind)
/** The three lines of the rg example in the SWAPPED-OUT CONTEXT section, as one cell (F6.5 added a paragraph after them). */
const promptLines = SYSTEM_PROMPT.split('\n')
const exampleStart = promptLines.indexOf('    import shlex', promptLines.indexOf('# SWAPPED-OUT CONTEXT'))
const EXAMPLE = promptLines.slice(exampleStart, exampleStart + 3).map(line => line.slice(4)).join('\n')
const launcherText = async (h, id) => (await h.ctx.wattCodeRuntime.logs({ runtimeId: id, source: 'launcher', executionId: null, cursor: null })).records.map(record => record.text).join('')

const scenarios = {
  async lookup() {
    const oldCode = 'tag = "MARK-OLD-CODE"\nshow_to_llm("MARK-" + "OLD-RESULT", size=200)'
    const rgCode = [
      'import shlex',
      `r = sh(r'''rg -n 'MARK-OLD|===== cycle' ''' + shlex.quote(str(SWAPPED_OUT)))`,
      `k = sh(r'''rg -n 'MARK-KEPT' ''' + shlex.quote(str(SWAPPED_OUT)))`,
      'show_to_llm(r.stdout + "KEPT=" + repr(k.stdout) + " rc=" + str(k.returncode), size=4000)',
    ].join('\n')
    const readCode = 'show_to_llm(read_file(SWAPPED_OUT, offset=1, limit=5), size=2000)'
    const h = await boot('f6-lookup', [
      exec(2000, 'c1', oldCode), done(2500, 'c2'),
      say(6500), exec(5000, 'c3', rgCode), exec(5200, 'c4', EXAMPLE), exec(5400, 'c5', readCode), say(6800), done(4000, 'c6'),
    ])
    await set(h)
    // The file's first line at the moment each request is made, and what the log says it must be.
    const atRequest = []
    h.adapter.onRequest = () => {
      const seq = pruneSeqs(h).at(-1)
      atRequest.push({ firstLine: read(h.runtimeId)?.split('\n')[0] ?? null, expected: seq === undefined ? null : swappedOutHeader(seq) })
    }
    await send(h, 'MARK-OLD-USER: fix the bug, keep tests/legacy/ untouched')
    await settle()
    const beforeAnySwap = read(h.runtimeId)
    await send(h, 'second task MARK-KEPT')
    await settle()
    const normal = h.adapter.normal
    const final = read(h.runtimeId)
    const result = {
      beforeAnySwap,
      atRequest,
      shapes: normal.map(request => shape(request.messages)),
      // normal[3] is the first request after the first swap; normal[7] the first after the second.
      oldMarkersInSwapRequest: ['MARK-OLD-USER', 'MARK-OLD-CODE', 'MARK-OLD-RESULT'].filter(mark => JSON.stringify(normal[3].messages).includes(mark)),
      keptInSwapRequest: JSON.stringify(normal[3].messages).includes('MARK-KEPT'),
      rgResult: lastToolText(normal[4]),
      exampleResult: lastToolText(normal[5]),
      readResult: lastToolText(normal[6]),
      prunes: pruneSeqs(h),
      finalFirstLine: final.split('\n')[0],
      finalTitles: final.split('\n').filter(line => line.startsWith('===== cycle')),
      finalHasFirstSwap: ['MARK-OLD-USER', 'tag = "MARK-OLD-CODE"', 'MARK-OLD-RESULT'].every(mark => final.includes(mark)),
      finalHasSecondSwap: final.includes(`[call execute_code]\n${rgCode}\n`) && final.includes(`[call execute_code]\n${readCode}\n`),
      finalEqualsRender: final === renderSwappedOut(events(h)),
      temporaryLeft: existsSync(`${fileOf(h.runtimeId)}.tmp`),
      gitStatus: execFileSync('git', ['-C', h.cwd, 'status', '--porcelain'], { encoding: 'utf8' }),
      fileInsideCwd: fileOf(h.runtimeId).startsWith(realpathSync(h.cwd)),
      toolNames: [...new Set(normal.flatMap(request => (request.tools ?? []).map(tool => tool.name)))].sort(),
      turnEnds: turnEnds(h),
    }
    await h.ctx.fiber.dispose()
    return result
  },

  async repair() {
    const where = 'show_to_llm(str(SWAPPED_OUT) + "|" + str(SWAPPED_OUT.is_file()), size=600)'
    const h = await boot('f6-repair', [
      exec(2000, 'c1', 'x = 1'), done(2500, 'c2'),
      say(6500), done(5000, 'c3'),
      done(5100, 'c4'),
      exec(5200, 'c5', where), done(5300, 'c6'),
      done(5400, 'c7'),
      done(5500, 'c8'),
    ])
    await set(h)
    const first = h.runtimeId
    await send(h, 'first task')
    await send(h, 'second task')
    await settle()
    const written = read(first)
    const result = { written: written === renderSwappedOut(events(h)), prunes: pruneSeqs(h).length }
    // Deleted: the next step puts it back.
    rmSync(fileOf(first))
    await send(h, 'third task')
    await settle()
    result.afterDelete = read(first) === written
    // Another runtime: its own directory gets the file before the step that could read it.
    const second = await h.ctx.wattCodeRuntime.create(h.sessionId)
    await h.ctx.wattCodeRuntime.select(h.sessionId, second.id, first, true)
    result.newRuntimeBeforeStep = read(second.id)
    await send(h, 'fourth task')
    await settle()
    result.newRuntimeFile = read(second.id) === written
    result.newRuntimeName = lastToolText(h.adapter.normal.at(-1))
    result.newRuntimePath = fileOf(second.id)
    // Unwritable: the step goes on and the launcher log says why.
    rmSync(fileOf(second.id))
    mkdirSync(fileOf(second.id))
    const requestsBefore = h.adapter.normal.length
    const launcherBefore = await launcherText(h, second.id)
    await send(h, 'fifth task')
    await settle()
    result.blockedRequests = h.adapter.normal.length - requestsBefore
    result.blockedLauncher = (await launcherText(h, second.id)).slice(launcherBefore.length)
    result.launcherHadItBefore = launcherBefore.includes('swapped-out.txt')
    rmSync(fileOf(second.id), { recursive: true })
    await send(h, 'sixth task')
    await settle()
    result.afterUnblock = read(second.id) === written
    result.prunesAtEnd = pruneSeqs(h).length
    result.turnEnds = turnEnds(h)
    await h.ctx.fiber.dispose()
    return result
  },

  async exit() {
    const mark = 'UNIQ-7f3a9c'
    // The cell finds the place by the header line, so its own code does not carry the marker.
    const show = 't = SWAPPED_OUT.read_text()\nshow_to_llm(t[t.index("--- user ---\\n") + 13:], size=64)'
    const h = await boot('f6-exit', [
      exec(2000, 'c1', 'x = 1'), done(2500, 'c2'),
      say(6500), say(5000), say(5050), exec(5100, 'c3', show), done(5200, 'c4'),
    ])
    await set(h)
    await send(h, `${mark} ${'filler '.repeat(200)}`)
    await send(h, 'second task')
    await settle()
    const normal = h.adapter.normal
    const whole = request => JSON.stringify({ messages: request.messages, tools: request.tools })
    const last = normal.at(-1)
    const result = {
      shapes: normal.map(request => shape(request.messages)),
      inFile: read(h.runtimeId).includes(mark),
      inFirstRequest: whole(normal[0]).includes(mark),
      // normal[3..5]: after the swap, nothing has read the file.
      withoutReading: normal.slice(3, 6).map(request => whole(request).includes(mark)),
      carriers: last.messages.filter(message => JSON.stringify(message).includes(mark)).map(message => message.role),
      shown: lastToolText(last),
      inToolsOrSystem: JSON.stringify(last.tools).includes(mark) || last.messages.some(message => message.role === 'system' && JSON.stringify(message).includes(mark)),
    }
    await h.ctx.fiber.dispose()
    return result
  },

  async nofile() {
    const names = 'show_to_llm(sorted(n for n in dir() if not n.startswith("_")), size=2000)'
    const h = await boot('f6-nofile', [exec(2000, 'c1', names), exec(2100, 'c2', EXAMPLE), done(2200, 'c3')])
    await send(h, 'task')
    await settle()
    const normal = h.adapter.normal
    const result = {
      example: EXAMPLE,
      names: lastToolText(normal[1]),
      exampleResult: lastToolText(normal[2]),
      file: read(h.runtimeId),
      path: fileOf(h.runtimeId),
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
  for (const dir of made) rmSync(dir, { recursive: true, force: true })
}
process.stdout.write(`${JSON.stringify(out)}\n`)
process.exit(0)
