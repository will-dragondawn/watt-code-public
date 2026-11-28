// @ts-nocheck -- run by tsx inside a temp dir whose node_modules symlink the target
// DSH packages (f1_env.py builds it per run); the bare imports below do not resolve
// in this repository tree, so this helper is deliberately outside any tsc project.
/**
 * F1 target-DSH harness (integration helper, run under tsx from a temp dir
 * whose node_modules symlink the target checkout).
 *
 * Loads the target packages programmatically, declares the `watt-f1` preset with
 * this project's built plugin artifact, drives the agent with the target's own
 * MockAdapter, and prints one JSON object with the observed facts. Scenarios:
 *
 *   ac1            execute_code -> next request shape/result/prompt
 *   ac2-complete   execute_code, plain text (steer), execute_code state, complete
 *   ac2-giveup     give_up stops; a later turn still steers
 *   ac3-oversize   one oversized show_to_llm result (no second truncation)
 *   ac3-env        fake credential marker is absent from executor env/argv
 *   ac3-oldhome    plugin refuses the old DSH home and a symlink alias
 *   f35-complete   F3.5: real events (execute_code, steered text, invalid complete,
 *                  complete) assembled by the target's chat Definitions + ours
 *   f35-giveup     F3.5: the same ending with give_up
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
import { mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { pathToFileURL } from 'node:url'

const scenario = process.argv[2] ?? 'ac1'
const target = process.env.WATT_CODE_TARGET_DSH
const artifact = process.env.F1_ARTIFACT
const python = process.env.F1_PYTHON
const oldHome = process.env.F1_OLD_HOME
const hostArtifact = process.env.F1_HOST
if (!target || !artifact || !python || !oldHome || !hostArtifact) {
  throw new Error('f1 helper: WATT_CODE_TARGET_DSH, F1_ARTIFACT, F1_PYTHON and F1_OLD_HOME are required')
}

const mock = await import(pathToFileURL(join(target, 'packages/core/agent-loop/tests/mock-adapter.ts')).href) as {
  MockAdapter: new (script: unknown[]) => { requests: GenerateOptions[] }
  textResponse: (text: string) => unknown
  toolCallResponse: (rawCallId: string, name: string, args: object) => unknown
}
const { MockAdapter, textResponse, toolCallResponse } = mock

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

/** Directories the scenario makes; removed when it ends, pass or fail. */
const made: string[] = []
const temp = (prefix: string) => { const dir = mkdtempSync(join(tmpdir(), prefix)); made.push(dir); return dir }

interface Harness {
  ctx: Context
  adapter: InstanceType<typeof MockAdapter>
  agent: Agent
}

async function harness(script: unknown[]): Promise<Harness> {
  const sessionCwd = temp('f1-session-')
  writeFileSync(join(sessionCwd, 'probe.txt'), 'session-cwd')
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
  await ctx.plugin(StorageJson as never, { root: join(process.env.DSH_HOME ?? '', 'storage') })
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
  // Deployment-style global tool that must be hidden by the preset restriction.
  ctx.tools.register({
    name: 'working_directory',
    description: 'deployment tool',
    parameters: { type: 'object', properties: {}, additionalProperties: false },
    output: { schema: { type: 'array', items: { type: 'object', additionalProperties: true } }, render: (_a: unknown, v: unknown) => v },
    execute: async () => [],
  } as never)
  const adapter = new ConversationAdapter(script)
  ctx.llm.registerAdapter(['mock'], adapter)
  await ctx.plugin({
    inject: ['agentPresets'],
    async* apply(child: Context) {
      yield await child.agentPresets.register({
        id: 'watt-code',
        plugins: [{ id: 'f1-agent', name: artifact, config: { python, oldHome } }],
      })
    },
  })
  const sessionId = `f1-${scenario}`
  const handle = await ctx.agents.create({
    sessionId: brandString<SessionId>(sessionId),
    agentOptions: { provider: 'mock', model: 'mock' },
    meta: { cwd: sessionCwd },
    setup: async (agentCtx: Context) => { await ctx.agentPresets.mount(agentCtx, 'watt-code') },
  })
  // F1.5 requires an explicit selection before a watt turn can reach the model.
  const runtime = (ctx as unknown as {
    wattCodeRuntime: {
      awaitAutoPrepare(session: string): Promise<void>
    }
  }).wattCodeRuntime
  // F1's expectations assume the old fixed 2048-byte limits (F3 made them a setting).
  await (runtime as unknown as { limits: { set(limits: unknown): Promise<unknown> } }).limits
    .set({ v: 1, showMaxBytes: 2048, resultMaxBytes: 2048 })
  // runtime-auto-create: the host creates and selects one for the new session.
  await runtime.awaitAutoPrepare(sessionId)
  return { ctx, adapter, agent: handle.agent }
}

async function send(h: Harness, text: string): Promise<void> {
  const idle = h.agent.whenIdle()
  h.agent.followup(createUserMessage({ content: [{ type: 'text', text }], source: { kind: 'user' } }))
  await idle
}

function messages(request: GenerateOptions | undefined): unknown[] {
  return request === undefined ? [] : request.messages
}

function lastToolResult(request: GenerateOptions | undefined): string {
  const list = messages(request) as { role?: string, content?: { type?: string, text?: string }[] }[]
  for (let index = list.length - 1; index >= 0; index -= 1) {
    const message = list[index]
    if (message?.role === 'tool') {
      return (message.content ?? []).flatMap(block => block.type === 'text' && typeof block.text === 'string' ? [block.text] : []).join('')
    }
  }
  return ''
}

function systemText(request: GenerateOptions | undefined): string {
  const list = messages(request) as { role?: string, content?: { type?: string, text?: string }[] }[]
  return list.filter(message => message.role === 'system')
    .flatMap(message => (message.content ?? []).flatMap(block => block.type === 'text' && typeof block.text === 'string' ? [block.text] : []))
    .join('\n')
}

function eventTypes(agent: Agent): string[] {
  return agent.session.snapshotEvents().map(event => event.type)
}

function turnEnds(agent: Agent): unknown[] {
  return agent.session.snapshotEvents().flatMap(event => event.type === 'turn/end' ? [event.data.reason] : [])
}

function userTexts(agent: Agent): string[] {
  return agent.session.snapshotEvents().flatMap(event => event.type === 'user/message'
    ? event.data.content.flatMap((block: { type: string, text?: string }) => block.type === 'text' && typeof block.text === 'string' ? [block.text] : [])
    : [])
}

async function ac1(): Promise<unknown> {
  const code = 'print("53")\na = 2 * 21\nshow_to_llm(a, size=128, level="warn")'
  const h = await harness([
    toolCallResponse('c1', 'execute_code', { code }),
    toolCallResponse('c2', 'complete', { content: 'finished' }),
  ])
  await send(h, 'run the code')
  const first = h.adapter.requests[0]
  const next = h.adapter.requests[1]
  const result = {
    toolNames: (first?.tools ?? []).map(tool => tool.name).sort(),
    tools: (first?.tools ?? []).map(tool => ({ name: tool.name, description: tool.description, parameters: tool.parameters })),
    toolResult: lastToolResult(next),
    toolResultCount: (messages(next) as { role?: string }[]).filter(message => message.role === 'tool').length,
    system: systemText(first),
    requests: h.adapter.requests.length,
    turnEnds: turnEnds(h.agent),
  }
  await h.ctx.fiber.dispose()
  return result
}

async function ac2Complete(): Promise<unknown> {
  const h = await harness([
    toolCallResponse('c1', 'execute_code', { code: 'a = 2 * 21' }),
    textResponse('thinking out loud'),
    toolCallResponse('c2', 'execute_code', { code: 'show_to_llm(a, size=16)' }),
    toolCallResponse('c3', 'complete', { content: 'done' }),
  ])
  await send(h, 'start')
  const result = {
    requests: h.adapter.requests.length,
    steerText: userTexts(h.agent).filter(text => text.includes('Continue using execute_code')),
    steeredRequestHasSteer: JSON.stringify(messages(h.adapter.requests[2])).includes('Continue using execute_code'),
    stateResult: lastToolResult(h.adapter.requests[3]),
    turnEnds: turnEnds(h.agent),
    events: eventTypes(h.agent),
  }
  await h.ctx.fiber.dispose()
  return result
}

async function ac2Cwd(): Promise<unknown> {
  const h = await harness([
    toolCallResponse('c1', 'execute_code', { code: 'show_to_llm(open("probe.txt").read(), size=64)' }),
    toolCallResponse('c2', 'complete', { content: 'done' }),
  ])
  await send(h, 'relative path check')
  const result = {
    toolResult: lastToolResult(h.adapter.requests[1]),
    hostProbe: readFileSync(`${process.cwd()}/probe.txt`, 'utf8'),
  }
  await h.ctx.fiber.dispose()
  return result
}

async function ac2Giveup(): Promise<unknown> {
  const h = await harness([
    toolCallResponse('c1', 'give_up', { preamble: 'blocked' }),
    textResponse('still here'),
    toolCallResponse('c2', 'complete', { content: 'ok' }),
  ])
  await send(h, 'first')
  const firstTurn = { requests: h.adapter.requests.length, turnEnds: turnEnds(h.agent) }
  await send(h, 'second')
  const result = {
    firstTurnRequests: firstTurn.requests,
    firstTurnEnds: firstTurn.turnEnds,
    requests: h.adapter.requests.length,
    secondTurnSteered: JSON.stringify(messages(h.adapter.requests[2])).includes('Continue using execute_code'),
    turnEnds: turnEnds(h.agent),
  }
  await h.ctx.fiber.dispose()
  return result
}

async function ac3Oversize(): Promise<unknown> {
  const h = await harness([
    toolCallResponse('c1', 'execute_code', { code: 'show_to_llm("X" * 5000, size=10**9)' }),
    toolCallResponse('c2', 'complete', { content: 'done' }),
  ])
  await send(h, 'oversize')
  const result = { toolResult: lastToolResult(h.adapter.requests[1]), requests: h.adapter.requests.length }
  await h.ctx.fiber.dispose()
  return result
}

async function ac3Env(): Promise<unknown> {
  process.env.WATT_FAKE_API_KEY = 'f1-fake-credential-marker'
  const h = await harness([
    toolCallResponse('c1', 'execute_code', {
      // The whole argv is checked for the marker inside the runtime; only the parts the
      // test asserts are shown, so the checkout path's length cannot push them past the size.
      code: [
        'import os, sys',
        'show_to_llm(os.environ.get("WATT_FAKE_API_KEY", "absent"), size=64)',
        'a = sys.argv',
        'show_to_llm("argv has the marker" if "f1-fake-credential-marker" in " ".join(a) else "argv clean", size=64)',
        'show_to_llm("/".join(a[0].split("/")[-2:]) + " --runtime-id " + a[a.index("--runtime-id") + 1] + " --socket " + a[a.index("--socket") + 1], size=256)',
      ].join('\n'),
    }),
    toolCallResponse('c2', 'complete', { content: 'done' }),
  ])
  await send(h, 'env check')
  const result = { toolResult: lastToolResult(h.adapter.requests[1]) }
  await h.ctx.fiber.dispose()
  return result
}

async function ac3Oldhome(): Promise<unknown> {
  const plugin = await import(pathToFileURL(artifact).href) as {
    apply: (ctx: unknown, config: unknown) => void
  }
  const fakeCtx = {
    tools: { register: () => undefined, restrict: () => undefined },
    systemPrompt: { section: () => undefined },
    subprocess: {},
    on: () => undefined,
    effect: () => undefined,
    get: () => undefined,
  }
  const attempt = (dshHome: string | undefined): string => {
    if (dshHome === undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME = dshHome
    try {
      plugin.apply(fakeCtx, { python, oldHome })
      return 'allowed'
    } catch (error) {
      return error instanceof Error ? error.message : String(error)
    }
  }
  const alias = join(temp('f1-alias-'), 'old-home-alias')
  symlinkSync(oldHome, alias)
  const result = {
    oldHome: attempt(oldHome),
    alias: attempt(alias),
    elsewhere: attempt(temp('f1-home-')),
    unset: attempt(undefined),
  }
  delete process.env.DSH_HOME
  return result
}

/** One chat view node, reduced to what F3.5 asserts. */
function chatSummary(snapshot: { order: readonly string[], nodes: Map<string, any> }): unknown[] {
  return snapshot.order.map((key) => {
    const node = snapshot.nodes.get(key)
    const item: Record<string, unknown> = { kind: node.kind, groupTree: node.groupTree ?? null, visibility: node.visibility }
    if (node.kind === 'tool-call') item.name = node.data.root.name ?? null
    if (node.kind === 'context') item.source = node.data.source?.kind ?? null
    if (node.kind === 'watt-code-final') {
      item.outcome = node.data.message.outcome
      item.text = node.data.message.text
      item.settled = node.data.settled
    }
    return item
  })
}

async function f35Chat(finalTool: 'complete' | 'give_up'): Promise<unknown> {
  const finalArgs = finalTool === 'complete' ? { content: '**Done.** 42' } : { preamble: 'Blocked: no access' }
  const h = await harness([
    toolCallResponse('c1', 'execute_code', { code: 'a = 2 * 21' }),
    textResponse('the answer is 42'),
    toolCallResponse('c2', 'complete', { text: 'wrong field' }),
    toolCallResponse('c3', finalTool, finalArgs),
  ])
  await send(h, 'start')
  const events = structuredClone(h.agent.session.snapshotEvents()) as any[]
  await h.ctx.fiber.dispose()

  const conversation = '@deepseek-ai/dsh-client-ui-conversation/src/client/conversation/assembler.ts'
  const nodes = (file: string) => import(`@deepseek-ai/dsh-client-ui-chat/src/client/conversation-nodes/${file}.ts`)
  const { ConversationNodeAssembler } = await import(conversation)
  const [assistant, view, command, compaction, fallback, inbox, message, retry, tool, turnError, maxTokens, tail, process_] = await Promise.all([
    nodes('assistant'), nodes('chat-snapshot-builder'), nodes('command'), nodes('compaction'), nodes('fallback'),
    nodes('inbox'), nodes('message'), nodes('retry'), nodes('tool'), nodes('turn-error'),
    nodes('turn-max-tokens'), nodes('turn-tail'), nodes('turn-process'),
  ])
  const { finalDefinition } = await import(pathToFileURL(join(dirname(artifact!), 'final-definition.js')).href)
  const definitions = [
    inbox.nextStepInboxDefinition, inbox.nextTurnInboxDefinition, message.messageDefinition, message.developerMessageDefinition,
    assistant.assistantDefinition, process_.turnProcessDefinition, process_.processEvidenceDefinition, tool.toolDefinition,
    command.commandDefinition, compaction.compactionDefinition, retry.retryDefinition,
    turnError.turnErrorDefinition, maxTokens.turnMaxTokensDefinition, tail.turnTailDefinition, finalDefinition,
  ]
  const assemble = (window: any[], older?: any[]) => {
    const a = new ConversationNodeAssembler(
      { entries: () => definitions, fallbackEntry: () => fallback.unknownFallbackDefinition },
      { entries: () => [view.chatViewDefinition] },
    )
    a.replaceWindow(window.map(event => ({ type: 'event', event })), older !== undefined)
    a.activateTarget('chat')
    if (older !== undefined) {
      a.prepend(older.map(event => ({ type: 'event', event })), false)
      a.flush()
    }
    return a
  }
  const finalResult = events.findIndex(event => event.type === 'tool/result' && event.data.message.source.callId === 'c3')
  const finalCall = events.findIndex(event => event.type === 'tool/call' && event.data.callId === 'c3')
  const legacy = events.map(event => {
    if (event.type !== 'tool/result' || event.data.meta === undefined) return event
    const { meta: _meta, ...data } = event.data
    return { ...event, data }
  })

  // Live: the window ends before the final step's model output; its arguments
  // then stream as live chunks before the durable events land.
  const finalStep = events[finalCall].data.step
  const liveStart = events.findIndex(event => event.type === 'step/start' && event.data.step === finalStep) + 1
  const live = assemble(events.slice(0, liveStart))
  const args = JSON.stringify(finalArgs)
  live.append({ type: 'transient', event: { type: 'assistant/live-chunk', seq: events[liveStart - 1].seq + 0.5, time: events[liveStart - 1].time, data: { attemptId: 'f35', turn: 1, step: finalStep, chunk: { type: 'tool-call-delta', index: 0, id: 'c3', name: finalTool, argumentsDelta: args.slice(0, 8) } } } })
  live.flush()
  const streaming = chatSummary(live.snapshot('chat'))
  for (const event of events.slice(liveStart)) live.append({ type: 'event', event })
  live.flush()

  return {
    finalMeta: events[finalResult]?.data.meta ?? null,
    invalidMeta: events.find(event => event.type === 'tool/result' && event.data.message.source.callId === 'c2')?.data.meta ?? null,
    turns: events.filter(event => event.type === 'turn/start').length,
    full: chatSummary(assemble(events).snapshot('chat')),
    paged: chatSummary(assemble(events.slice(finalResult), events.slice(0, finalResult)).snapshot('chat')),
    legacy: chatSummary(assemble(legacy).snapshot('chat')),
    streaming,
    liveEnded: chatSummary(live.snapshot('chat')),
  }
}

const scenarios: Record<string, () => Promise<unknown>> = {
  ac1,
  'ac2-complete': ac2Complete,
  'ac2-giveup': ac2Giveup,
  'ac2-cwd': ac2Cwd,
  'ac3-oversize': ac3Oversize,
  'ac3-env': ac3Env,
  'ac3-oldhome': ac3Oldhome,
  'f35-complete': () => f35Chat('complete'),
  'f35-giveup': () => f35Chat('give_up'),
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
