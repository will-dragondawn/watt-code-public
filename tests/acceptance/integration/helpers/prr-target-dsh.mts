// @ts-nocheck -- run by tsx inside a temp dir whose node_modules symlink the target
// DSH packages (f1_env.py builds it per run); the bare imports below do not resolve
// in this repository tree, so this helper is deliberately outside any tsc project.
/**
 * preset-registration target-DSH harness: the real host plugin, the profile's
 * `watt-code` preset, and test plugins that register Watt Code presets through
 * `ctx.wattCodeRuntime.registerPreset`, as Chat Hall will.
 *
 * Scenarios:
 *   ac1         a registered preset: listed, its definition, a session's tools,
 *               system prompt and automatic runtime
 *   ac2         validation, the profile's id, and a host whose preset-plugin
 *               entry is missing (the built host copied to a directory without
 *               the preset plugin next to it: no hook in the product)
 *   ac3         replacing: new sessions use the new slot, an open session keeps
 *               its prompt, the first registration's dispose does nothing,
 *               register / unregister / register sent at once
 *   ac4         dispose, the calling plugin unloaded, the preset registry reloaded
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
import { cpSync, mkdtempSync, rmSync, symlinkSync } from 'node:fs'
import { createRequire } from 'node:module'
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
const { MockAdapter, toolCallResponse } = await import(pathToFileURL(join(target, 'packages/core/agent-loop/tests/mock-adapter.ts')).href)
const { BASE_PROBE_INSTRUCTION } = await import(pathToFileURL(join(dist, 'swap-base-probe.js')).href)
const yaml = await import(pathToFileURL(createRequire(join(target, 'packages/credentials/credentials-local/package.json')).resolve('yaml')).href)

const textOf = message => (message.content ?? []).map(block => block.text ?? '').join('')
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

const done = id => toolCallResponse(id, 'complete', { content: 'ok' })

/** One host process with the profile's `watt-code` preset; `host` defaults to the built host. */
async function boot(replies, host = hostArtifact) {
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
  const hostModule = await import(pathToFileURL(host).href)
  await ctx.plugin({ name: 'watt-code-runtime-host', inject: hostModule.inject, apply: hostModule.apply }, { python, oldHome })
  const h = { ctx, runtime: ctx.wattCodeRuntime, adapter: new ScriptedAdapter(replies), cwd: temp('prr-cwd-') }
  ctx.llm.registerAdapter(['mock'], h.adapter)
  h.registry = await ctx.plugin(AgentPresets, { default: 'watt-code' })
  // The profile's preset, as preset.patch.yml declares it.
  await ctx.plugin({
    inject: ['agentPresets'],
    async* apply(child) {
      yield await child.agentPresets.register({ id: 'watt-code', name: 'Watt Code single-entry agent', plugins: [{ id: 'watt-code-plugin', name: artifact, config: { oldHome } }] })
    },
  })
  return h
}

/** A calling plugin, as Chat Hall registers its seat presets: inject both services, one ctx.effect. */
function caller(definition, events = []) {
  return {
    name: 'prr-caller',
    inject: ['agentPresets', 'wattCodeRuntime'],
    apply(c) {
      events.push('apply')
      c.effect(() => c.wattCodeRuntime.registerPreset(definition), 'prr: preset')
    },
  }
}

const slotted = (id, text) => ({ id, name: `Preset ${id}`, slots: [{ kind: 'text', text, order: 100 }] })
const ids = async h => (await h.ctx.agentPresets.list()).map(row => row.id).sort()
const row = async (h, id) => (await h.ctx.agentPresets.list()).find(item => item.id === id)
const settle = ms => new Promise(resolve => setTimeout(resolve, ms))
const message = error => (error instanceof Error ? error.message : String(error))

async function rejection(promise) {
  try { await promise; return null } catch (error) { return message(error) }
}

let sessions = 0
async function open(h, preset) {
  sessions += 1
  const id = `prr-${scenario}-${String(sessions)}-${String(Date.now())}`
  const handle = await h.ctx.agents.create({
    sessionId: brandString(id),
    agentOptions: { provider: 'mock', model: 'mock' },
    meta: { cwd: h.cwd },
    setup: async (agentCtx) => { await h.ctx.agentPresets.mount(agentCtx, preset) },
  })
  return { id, agent: handle.agent }
}

async function send(session, text) {
  const idle = session.agent.whenIdle()
  session.agent.followup(createUserMessage({ content: [{ type: 'text', text }], source: { kind: 'user' } }))
  await idle
}

const systemOf = request => (request?.messages ?? []).filter(item => item.role === 'system').map(textOf).join('\n')
const lastSystem = h => systemOf(h.adapter.requests.at(-1))

async function stopAll(h) {
  for (const item of await h.runtime.list()) if (item.state !== 'dead') await h.runtime.stop(item.id)
}

const scenarios = {
  async ac1() {
    const h = await boot([done('a1')])
    await h.ctx.plugin(caller(slotted('alpha', 'ALPHA-SLOT: review the parser.')))
    const listed = await row(h, 'alpha')
    const document = await h.ctx.agentPresets.readDocument('alpha')
    const plugins = yaml.parse(document.content)
    const session = await open(h, 'alpha')
    await h.runtime.awaitAutoPrepare(session.id)
    await send(session, 'go')
    const request = h.adapter.requests.at(-1)
    const list = await h.runtime.list()
    const result = {
      ids: await ids(h),
      listed,
      plugins,
      presetPlugin: join(dirname(dirname(dist)), 'dsh-preset-plugin', 'index.js'),
      oldHome,
      tools: (request?.tools ?? []).map(tool => tool.name).sort(),
      system: systemOf(request),
      runtimes: list.filter(item => item.sessionId === session.id).map(item => item.state),
      bound: h.runtime.boundRuntime(session.id) === list.find(item => item.sessionId === session.id)?.id,
    }
    await stopAll(h)
    await h.ctx.fiber.dispose()
    return result
  },

  async ac2() {
    const h = await boot([done('w1')])
    const before = await ids(h)
    const refused = {
      unknownKind: await rejection(h.runtime.registerPreset({ id: 'alpha', name: 'A', slots: [{ kind: 'url', url: 'x' }] })),
      extraKey: await rejection(h.runtime.registerPreset({ id: 'alpha', name: 'A', slots: [{ kind: 'text', text: 'x', extra: 1 }] })),
      emptyName: await rejection(h.runtime.registerPreset({ id: 'alpha', name: '', slots: [] })),
    }
    const afterRefused = await ids(h)
    const duplicate = await rejection(h.runtime.registerPreset({ id: 'watt-code', name: 'Not mine', slots: [] }))
    const wattCode = await row(h, 'watt-code')
    const wattDocument = yaml.parse((await h.ctx.agentPresets.readDocument('watt-code')).content)
    const session = await open(h, 'watt-code')
    await h.runtime.awaitAutoPrepare(session.id)
    await send(session, 'go')
    const wattWorks = (h.adapter.requests.at(-1)?.tools ?? []).length === 4
    await stopAll(h)
    await h.ctx.fiber.dispose()

    // The built host copied where no preset plugin sits next to it: its entry does not exist.
    const copy = temp('prr-host-copy-')
    cpSync(dist, join(copy, 'dsh-plugin', 'dist'), { recursive: true })
    symlinkSync(join(dirname(dist), 'node_modules'), join(copy, 'dsh-plugin', 'node_modules'))
    const b = await boot([], join(copy, 'dsh-plugin', 'dist', 'host.js'))
    const broken = await rejection(b.runtime.registerPreset(slotted('alpha', 'x')))
    const brokenIds = await ids(b)
    await b.ctx.fiber.dispose()
    return { before, refused, afterRefused, duplicate, wattCode, wattDocument, wattWorks, broken, brokenIds }
  },

  async ac3() {
    const h = await boot([done('o1'), done('n1'), done('o2')])
    const first = await h.runtime.registerPreset(slotted('alpha', 'FIRST-SLOT'))
    const old = await open(h, 'alpha')
    await h.runtime.awaitAutoPrepare(old.id)
    await send(old, 'one')
    const oldPrompt = lastSystem(h)
    const second = await h.runtime.registerPreset(slotted('alpha', 'SECOND-SLOT'))
    const fresh = await open(h, 'alpha')
    await h.runtime.awaitAutoPrepare(fresh.id)
    await send(fresh, 'new')
    const freshPrompt = lastSystem(h)
    await send(old, 'two')
    const oldAgain = lastSystem(h)
    await first()
    const afterFirstDispose = await ids(h)
    // Three calls at once: register, the second registration's dispose, register.
    const third = h.runtime.registerPreset(slotted('alpha', 'THIRD-SLOT'))
    const undo = second()
    const fourth = h.runtime.registerPreset(slotted('alpha', 'FOURTH-SLOT'))
    const settled = await Promise.allSettled([third, undo, fourth])
    const document = yaml.parse((await h.ctx.agentPresets.readDocument('alpha')).content)
    const table = [...h.runtime.registered.keys()]
    const result = {
      oldHasFirst: oldPrompt.includes('FIRST-SLOT'),
      freshHasSecond: freshPrompt.includes('SECOND-SLOT') && !freshPrompt.includes('FIRST-SLOT'),
      oldUnchanged: oldAgain === oldPrompt,
      afterFirstDispose,
      settled: settled.map(item => item.status),
      lastSlots: document[0]?.config?.slots,
      alphaRows: (await h.ctx.agentPresets.list()).filter(item => item.id === 'alpha').length,
      table,
    }
    // The third registration was replaced by the fourth: its dispose does nothing; the fourth's removes it.
    await (await third)()
    result.afterStaleDispose = await ids(h)
    await (await fourth)()
    result.afterLiveDispose = await ids(h)
    await stopAll(h)
    await h.ctx.fiber.dispose()
    return result
  },

  async ac4() {
    const h = await boot([])
    const dispose = await h.runtime.registerPreset(slotted('alpha', 'x'))
    const registered = await ids(h)
    await dispose()
    const afterDispose = await ids(h)
    const events = []
    const plugin = await h.ctx.plugin(caller(slotted('beta', 'y'), events))
    await settle(300)
    const withPlugin = await ids(h)
    await plugin.dispose()
    await settle(300)
    const afterUnload = await ids(h)
    // Reload the preset registry: runtime registrations are gone, the caller reloads and registers again.
    await h.ctx.plugin(caller(slotted('gamma', 'z'), events))
    await settle(300)
    const beforeReload = await ids(h)
    await h.registry.dispose()
    h.registry = await h.ctx.plugin(AgentPresets, { default: 'watt-code' })
    await settle(1000)
    const afterReload = await ids(h)
    await h.ctx.fiber.dispose()
    return { registered, afterDispose, withPlugin, afterUnload, beforeReload, afterReload, applies: events.length }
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
