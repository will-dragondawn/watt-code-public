// @ts-nocheck -- run by tsx inside a temp dir whose node_modules symlink the target
// DSH packages (f1_env.py builds it per run); the bare imports below do not resolve
// in this repository tree, so this helper is deliberately outside any tsc project.
/**
 * runtime-permissions target-DSH harness: the real host and preset plugins, the
 * target's sandbox policy and Seatbelt provider, and its MockAdapter as the model.
 * A permission switch is the `sandbox/mode` event the selector writes
 * (setSandboxMode). Working directories live under the home directory: /tmp and
 * the system temp directory are writable under workspace-write anyway, so a
 * sentinel there would prove nothing.
 *
 * Scenarios:
 *   ac1  workspace-write and danger-full-access sessions, automatic runtimes, sentinels
 *   ac2  a switch marks, locks and refuses; a running job finishes; switching back keeps x;
 *        after a host restart the mismatch is listed before any message
 *   ac3  no automatic replacement; create + select a new runtime; selecting an old-mode one
 *   ac4  git in a linked worktree (the main .git is writable as a whole); the main checkout stays closed;
 *        a .git pointing outside opens nothing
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
import SandboxPolicy, { setSandboxMode } from '@deepseek-ai/dsh-sandbox-policy'
import CredentialsLocal from '@deepseek-ai/dsh-credentials-local'
import TypertRegistry from '@deepseek-ai/dsh-typert-registry'
import { brandString } from '@deepseek-ai/dsh-brand'
import { execFileSync } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'
import { pathToFileURL } from 'node:url'

const made: string[] = []
const base = join(homedir(), '.cache', 'watt-code', 'test-tmp')
mkdirSync(base, { recursive: true })
const homeTemp = (prefix) => { const dir = realpathSync(mkdtempSync(join(base, prefix))); made.push(dir); return dir }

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

const textOf = message => (message.content ?? []).map(block => block.text ?? '').join('')
const isProbe = options => options.messages.some(message => message.role === 'user' && textOf(message) === BASE_PROBE_INSTRUCTION)

class ScriptedAdapter extends MockAdapter {
  override async * stream(options) {
    if (isProbe(options)) {
      yield { type: 'usage', usage: { inputTokens: 1, outputTokens: 1 } }
      yield { type: 'finish', reason: { kind: 'stop' } }
      return
    }
    yield* super.stream(options)
  }
}

/** mode: the policy default, which a session without a switch of its own resolves to (as a new session under a default preset). */
async function boot(replies = [], mode = 'workspace-write') {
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
  await ctx.plugin(SandboxPolicy, { mode, workspaceRoot: process.cwd() })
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
      yield await child.agentPresets.register({ id: 'watt-code', plugins: [{ id: 'rp-agent', name: artifact, config: { oldHome } }] })
    },
  })
  return { ctx, adapter, runtime: ctx.wattCodeRuntime }
}

async function agent(h, sessionId, { cwd, seed } = {}) {
  const handle = await h.ctx.agents.create({
    sessionId: brandString(sessionId),
    agentOptions: { provider: 'mock', model: 'mock' },
    meta: { cwd },
    ...seed === undefined ? {} : { seed },
    setup: async (agentCtx) => { await h.ctx.agentPresets.mount(agentCtx, 'watt-code') },
  })
  return handle.agent
}

async function send(a, text) {
  const idle = a.whenIdle()
  a.followup(createUserMessage({ content: [{ type: 'text', text }], source: { kind: 'user' } }))
  await idle
}

const settle = ms => new Promise(resolve => setTimeout(resolve, ms))
const mine = (list, sessionId) => list.filter(item => item.sessionId === sessionId)
async function prepared(h, sessionId) {
  await h.runtime.awaitAutoPrepare(sessionId)
  return h.runtime.boundRuntime(sessionId) ?? null
}
async function run(h, sessionId, code) {
  const result = await h.runtime.execute(sessionId, code, new AbortController().signal, 2048)
  return { kind: result.outcome.kind, sandbox: result.outcome.sandbox ?? null, text: result.outputs.map(o => o.text).join('') }
}
/** Python that tries to write each path and shows 'ok' or the error class per path. */
const writes = paths => [
  'r = []',
  `for p in ${JSON.stringify(paths)}:`,
  '    try:',
  "        open(p, 'w').write('x')",
  "        r.append('ok')",
  '    except OSError as e:',
  '        r.append(type(e).__name__)',
  "show_to_llm(' '.join(r), size=200)",
].join('\n')
const resultTexts = a => a.session.snapshotEvents().filter(event => event.type === 'tool/result')
  .map(event => (event.data.message?.content ?? []).map(block => block.text ?? '').join(''))
const GIT_ENV = { ...process.env, GIT_AUTHOR_NAME: 'x', GIT_AUTHOR_EMAIL: 'x@x', GIT_COMMITTER_NAME: 'x', GIT_COMMITTER_EMAIL: 'x@x' }
const git = (cwd, ...args) => execFileSync('git', args, { cwd, env: GIT_ENV, stdio: ['ignore', 'pipe', 'pipe'] }).toString()

const scenarios = {
  async ac1() {
    const root = homeTemp('rp-ac1-')
    const result = {}
    for (const mode of ['workspace-write', 'danger-full-access']) {
      const h = await boot([], mode)
      const cwd = join(root, mode, 'project')
      const sibling = join(root, mode, 'sibling')
      mkdirSync(cwd, { recursive: true })
      mkdirSync(sibling, { recursive: true })
      // A new session; its runtime is the automatic one.
      const id = `rp-ac1-${mode}`
      await agent(h, id, { cwd })
      const runtimeId = await prepared(h, id)
      const ran = await run(h, id, writes([join(cwd, 'inside.txt'), join(sibling, 'outside.txt')]))
      const listed = (await h.runtime.list()).find(item => item.id === runtimeId)
      result[mode] = { ran, inside: existsSync(join(cwd, 'inside.txt')), outside: existsSync(join(sibling, 'outside.txt')), sandbox: listed?.sandbox ?? null, state: listed?.state ?? null }
      await h.ctx.fiber.dispose()
    }
    return result
  },

  async ac2() {
    const root = homeTemp('rp-ac2-')
    const cwd = join(root, 'project')
    mkdirSync(cwd)
    const sentinel = join(cwd, 'after-switch.txt')
    const jobMark = join(cwd, 'job-done.txt')
    let h = await boot([
      toolCallResponse('c1', 'execute_code', { code: `open(${JSON.stringify(sentinel)}, 'w').write('x')` }),
      toolCallResponse('c2', 'complete', { content: 'ok' }),
    ])
    const id = 'rp-ac2'
    const a = await agent(h, id, { cwd })
    const runtimeId = await prepared(h, id)
    const r = {}
    r.define = await run(h, id, `x = 41\njob = sh_bg('sleep 2; echo done > ${jobMark}', purpose='finish after the switch')\nshow_to_llm('started', size=20)`)
    setSandboxMode(a.session, 'danger-full-access')
    r.listed = (await h.runtime.list()).find(item => item.id === runtimeId)
    r.direct = await run(h, id, writes([sentinel]))
    await send(a, 'Write the file.')
    r.modelResult = resultTexts(a)[0] ?? null
    r.sentinelExists = existsSync(sentinel)
    await settle(3000)
    r.jobFinished = existsSync(jobMark)
    setSandboxMode(a.session, 'workspace-write')
    const back = (await h.runtime.list()).find(item => item.id === runtimeId)
    r.listedBack = back === undefined ? 'missing' : back.permissionChanged
    r.back = await run(h, id, 'show_to_llm(x + 1, size=10)')
    // Host restart with the session switched: the mismatch is listed as soon as the session is open again.
    setSandboxMode(a.session, 'danger-full-access')
    const log = structuredClone(a.session.snapshotEvents())
    await h.ctx.fiber.dispose()
    h = await boot()
    await agent(h, id, { cwd, seed: log })
    await settle(500)
    r.afterRestart = (await h.runtime.list()).find(item => item.id === runtimeId)?.permissionChanged ?? 'missing'
    await h.ctx.fiber.dispose()
    return r
  },

  async ac3() {
    const root = homeTemp('rp-ac3-')
    const cwd = join(root, 'project')
    mkdirSync(cwd)
    const h = await boot()
    const id = 'rp-ac3'
    const a = await agent(h, id, { cwd })
    const first = await prepared(h, id)
    const spare = await h.runtime.create(id)
    const ids = list => list.map(item => item.id).sort()
    const r = {}
    const before = ids(await h.runtime.list())
    // A blank session (no message yet) is switched: nothing is replaced.
    setSandboxMode(a.session, 'danger-full-access')
    await settle(1000)
    r.sameIds = JSON.stringify(ids(await h.runtime.list())) === JSON.stringify(before)
    r.boundStill = h.runtime.boundRuntime(id) === first
    const fresh = await h.runtime.create(id)
    r.freshSandbox = fresh.sandbox
    await h.runtime.select(id, fresh.id, first, true)
    r.freshRan = await run(h, id, 'show_to_llm(1, size=10)')
    const listed = await h.runtime.list()
    r.oldState = listed.find(item => item.id === first)?.state ?? null
    r.notices = h.runtime.pendingNotices(id).map(notice => ({ reason: notice.reason, variables: notice.variables }))
    // Selecting the spare one, made under the old mode: mismatched at once.
    await h.runtime.select(id, spare.id, fresh.id, true)
    r.spare = (await h.runtime.list()).find(item => item.id === spare.id)?.permissionChanged ?? 'missing'
    r.spareRan = await run(h, id, 'show_to_llm(2, size=10)')
    await h.ctx.fiber.dispose()
    return r
  },

  async ac4() {
    const root = homeTemp('rp-ac4-')
    const main = join(root, 'main')
    mkdirSync(main)
    git(main, 'init', '-q', '-b', 'main')
    writeFileSync(join(main, 'a.txt'), 'a\n')
    git(main, 'add', '.')
    git(main, 'commit', '-qm', 'init')
    git(main, 'worktree', 'add', '-q', join(root, 'wt'), '-b', 'wt')
    const wt = join(root, 'wt')
    const common = join(main, '.git')
    const h = await boot()
    const id = 'rp-ac4'
    await agent(h, id, { cwd: wt })
    await prepared(h, id)
    git(main, 'branch', 'to-delete')
    const commands = [
      'echo b > b.txt && git add b.txt',
      'git -c user.name=x -c user.email=x@x commit -qm from-runtime',
      'echo c > c.txt && git add c.txt && git stash -q',
      'git checkout -q -b wt2',
      'git branch -d to-delete',
      'git gc -q',
    ]
    const code = [
      'codes = []',
      'errs = []',
      `for c in ${JSON.stringify(commands)}:`,
      '    r = sh(c)',
      '    codes.append(r.returncode)',
      "    errs.append('packed-refs.lock' in r.stderr)",
      "show_to_llm(' '.join(map(str, codes)) + ' ' + str(any(errs)), size=100)",
    ].join('\n')
    const r = {}
    r.git = await run(h, id, code)
    r.mainLog = git(main, 'log', '--format=%s', 'wt').trim().split('\n')
    // Overwrites the main config with 'x': read the log first.
    r.closed = await run(h, id, writes([join(common, 'hooks', 'x'), join(common, 'config'), join(main, 'a.txt')]))
    r.mainA = readFileSync(join(main, 'a.txt'), 'utf8')
    r.hookExists = existsSync(join(common, 'hooks', 'x'))
    // A .git pointing outside: nothing there opens up.
    const plain = join(root, 'plain')
    const elsewhere = join(root, 'elsewhere', 'worktrees', 'x')
    mkdirSync(plain)
    mkdirSync(elsewhere, { recursive: true })
    mkdirSync(join(root, 'elsewhere', 'objects'))
    writeFileSync(join(elsewhere, 'gitdir'), `${join(root, 'someone-else', '.git')}\n`)
    writeFileSync(join(plain, '.git'), `gitdir: ${elsewhere}\n`)
    await agent(h, 'rp-ac4-outside', { cwd: plain })
    await prepared(h, 'rp-ac4-outside')
    r.outside = await run(h, 'rp-ac4-outside', writes([join(root, 'elsewhere', 'objects', 'x'), join(elsewhere, 'x')]))
    await h.ctx.fiber.dispose()
    return r
  },
}

let result
try {
  result = await scenarios[scenario]()
} finally {
  for (const dir of made) rmSync(dir, { recursive: true, force: true })
}
process.stdout.write(`${JSON.stringify(result)}\n`, () => process.exit(0))
