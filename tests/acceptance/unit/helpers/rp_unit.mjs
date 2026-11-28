// runtime-permissions unit checks against the built plugin modules. The Python
// test files call this helper with a scenario name and assert on the JSON.
import { execFileSync } from 'node:child_process'
import { chmodSync, existsSync, linkSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import { homedir, tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { pathToFileURL } from 'node:url'

const root = process.env.RP_PLUGIN_ROOT
const scenario = process.argv[2]
if (!root) throw new Error('RP_PLUGIN_ROOT is required')
const load = name => import(pathToFileURL(join(root, 'dist', name)).href)
const made = []
const temp = (prefix) => { const dir = realpathSync(mkdtempSync(join(tmpdir(), prefix))); made.push(dir); return dir }
// Repositories for the manager checks live outside /tmp and the system temp
// directory: those are writable under workspace-write, so a .git pointing
// there is never a worktree.
const homeTemp = (prefix) => {
  const base = join(homedir(), '.cache', 'watt-code', 'test-tmp')
  mkdirSync(base, { recursive: true })
  const dir = realpathSync(mkdtempSync(join(base, prefix)))
  made.push(dir)
  return dir
}
// Socket roots: the test entry's TMPDIR is short enough for a 104-byte Unix socket path.
const socketTemp = () => temp('rp-')
const NO_CREDENTIALS = { async readRecord() { throw new Error('not used') }, async modifyRecord() { throw new Error('not used') }, async deleteRecord() { throw new Error('not used') } }
const GIT_ENV = { ...process.env, GIT_AUTHOR_NAME: 'x', GIT_AUTHOR_EMAIL: 'x@x', GIT_COMMITTER_NAME: 'x', GIT_COMMITTER_EMAIL: 'x@x' }
// The real git, resolved before any test puts a fake one first on PATH.
const REAL_GIT = execFileSync('/usr/bin/which', ['git']).toString().trim()
const git = (cwd, ...args) => execFileSync(REAL_GIT, args, { cwd, env: GIT_ENV, stdio: ['ignore', 'pipe', 'pipe'] }).toString()
const within2s = async (call) => {
  const started = Date.now()
  const value = await Promise.race([call, new Promise(resolve => setTimeout(() => resolve('waited'), 2000))])
  return { value, ms: Date.now() - started }
}

/** A main repository with one linked worktree `wt`; paths are real. */
function repository(base) {
  const main = join(base, 'main')
  mkdirSync(main)
  git(main, 'init', '-q', '-b', 'main')
  writeFileSync(join(main, 'a.txt'), 'a\n')
  git(main, 'add', '.')
  git(main, 'commit', '-qm', 'init')
  git(main, 'worktree', 'add', '-q', join(base, 'wt'), '-b', 'wt')
  const wt = join(base, 'wt')
  const common = join(main, '.git')
  return { main, wt, common, gitDir: join(common, 'worktrees', 'wt'), clone: (() => { git(base, 'clone', '-q', main, 'clone'); return join(base, 'clone') })() }
}

/**
 * The seven .git forms invariant 8 refuses, each planted in a fresh real
 * worktree. Each returns the cwd to start the runtime in.
 */
const FORMS = {
  // A directory outside the working directory without a back-pointer to this worktree.
  outside(base) {
    const r = repository(base)
    const elsewhere = join(base, 'elsewhere', 'worktrees', 'x')
    mkdirSync(elsewhere, { recursive: true })
    writeFileSync(join(elsewhere, 'gitdir'), `${join(base, 'someone-else', '.git')}\n`)
    writeFileSync(join(r.wt, '.git'), `gitdir: ${elsewhere}\n`)
    return r.wt
  },
  // A forged structure inside the working directory, back-pointer included.
  forgedInside(base) {
    const r = repository(base)
    const forged = join(r.wt, 'forged', 'worktrees', 'x')
    mkdirSync(join(r.wt, 'forged', 'objects'), { recursive: true })
    mkdirSync(forged, { recursive: true })
    writeFileSync(join(forged, 'gitdir'), `${join(r.wt, '.git')}\n`)
    writeFileSync(join(r.wt, '.git'), `gitdir: ${forged}\n`)
    return r.wt
  },
  // cwd's parent is named worktrees and .git points at cwd itself.
  parentNamedWorktrees(base) {
    const cwd = join(base, 'repo', 'worktrees', 'c')
    mkdirSync(cwd, { recursive: true })
    mkdirSync(join(base, 'repo', 'objects'))
    writeFileSync(join(cwd, 'gitdir'), `${join(cwd, '.git')}\n`)
    writeFileSync(join(cwd, '.git'), `gitdir: ${cwd}\n`)
    return cwd
  },
  // cwd itself is named worktrees and .git points at a child of it.
  selfNamedWorktrees(base) {
    const cwd = join(base, 'repo', 'worktrees')
    mkdirSync(join(cwd, 'sub'), { recursive: true })
    mkdirSync(join(base, 'repo', 'objects'))
    writeFileSync(join(cwd, 'sub', 'gitdir'), `${join(cwd, '.git')}\n`)
    writeFileSync(join(cwd, '.git'), `gitdir: ${join(cwd, 'sub')}\n`)
    return cwd
  },
  // .git is a symlink to a file with the very content git wrote.
  symlink(base) {
    const r = repository(base)
    const copy = join(base, 'pointer')
    writeFileSync(copy, readFileSync(join(r.wt, '.git')))
    rmSync(join(r.wt, '.git'))
    symlinkSync(copy, join(r.wt, '.git'))
    return r.wt
  },
  // .git is the file git wrote, with a second name elsewhere.
  hardLink(base) {
    const r = repository(base)
    linkSync(join(r.wt, '.git'), join(base, 'second-name'))
    return r.wt
  },
  fifo(base) {
    const r = repository(base)
    rmSync(join(r.wt, '.git'))
    execFileSync('mkfifo', [join(r.wt, '.git')])
    return r.wt
  },
}

/** A file outside every working directory whose bytes must not change. */
function sentinel(base) {
  const path = join(base, 'sentinel')
  writeFileSync(path, 'outside\n')
  return path
}

/** A manager whose sandbox records the policy and refuses to start anything. */
async function manager(modes, python = '/usr/bin/false', identityLookup = async () => ({ kind: 'gone' })) {
  const { RuntimeManager } = await load('runtime-manager.js')
  const { emptyRegistry } = await load('runtime-protocol.js')
  let state = emptyRegistry()
  const store = { snapshot: () => state, async mutate(fn) { state = await fn(state); return state } }
  const policies = []
  const sandbox = { async confine(argv, policy) { policies.push(policy); throw new Error('recorded') } }
  const m = new RuntimeManager(store, sandbox, NO_CREDENTIALS, {
    python, scriptPath: '/nonexistent/server.py', identityScriptPath: '/nonexistent/identity.py',
    dshHome: temp('rp-home-'), socketRoot: socketTemp(),
    sessionMode: id => modes[id],
    identityLookup,
  })
  return { m, policies, store: () => state }
}

/** The extra writable roots `create` passed to confine for a session in cwd. */
async function extraRoots(cwd, mode = 'workspace-write') {
  const { m, policies } = await manager({ s: mode })
  m.ensureSession('s', cwd)
  const started = Date.now()
  const outcome = await m.create('s').then(() => 'created', error => error.message)
  const ms = Date.now() - started
  m.dispose()
  const policy = policies[0]
  // The first two extras are the runtime directory and the socket root, the same for every cwd.
  return { confined: policies.length, extra: policy === undefined ? null : policy.additionalWritableRoots.slice(2), base: policy === undefined ? null : policy.additionalWritableRoots.length >= 2, ms, outcome }
}

const scenarios = {
  async worktree() {
    const { worktreeGitRoots } = await load('worktree-roots.js')
    // A fake git first on PATH: any git run by the host writes its marker.
    const bin = temp('rp-bin-')
    const marker = join(bin, 'ran')
    writeFileSync(join(bin, 'git'), `#!/bin/sh\necho ran > '${marker}'\nexit 0\n`)
    chmodSync(join(bin, 'git'), 0o755)
    const out = { direct: {}, forms: {}, manager: {} }

    const base = temp('rp-wt-')
    const r = repository(base)
    process.env.PATH = `${bin}:${process.env.PATH}`
    out.direct.worktree = await worktreeGitRoots(r.wt, [r.wt])
    out.direct.expected = [r.common]
    out.direct.clone = await worktreeGitRoots(r.clone, [r.clone])
    const plain = join(base, 'plain')
    mkdirSync(plain)
    out.direct.plain = await worktreeGitRoots(plain, [plain])
    // Already writable: the same worktree with its common dir under a writable root.
    out.direct.underWritable = await worktreeGitRoots(r.wt, [r.wt, base])
    // No logs directory in the common dir (a bare repository's worktree has none).
    const b2 = temp('rp-wt-')
    const r2 = repository(b2)
    rmSync(join(r2.common, 'logs'), { recursive: true })
    out.direct.noLogs = await worktreeGitRoots(r2.wt, [r2.wt])
    out.direct.noLogsExpected = [r2.common]

    for (const [name, plant] of Object.entries(FORMS)) {
      const b = temp('rp-form-')
      const keep = sentinel(b)
      const cwd = plant(b)
      const { value, ms } = await within2s(worktreeGitRoots(cwd, [cwd]))
      out.forms[name] = { roots: value, ms, sentinel: readFileSync(keep, 'utf8') === 'outside\n' }
    }

    // Through the manager: what create passes to confine.
    const mb = homeTemp('rp-mgr-')
    const mr = repository(mb)
    out.manager.worktree = await extraRoots(mr.wt)
    out.manager.worktreeExpected = [mr.common]
    out.manager.clone = await extraRoots(mr.clone)
    const mplain = join(mb, 'plain')
    mkdirSync(mplain)
    out.manager.plain = await extraRoots(mplain)
    // Under /tmp the common dir is already writable: not a worktree.
    out.manager.underTmp = await extraRoots(r.wt)
    out.manager.forms = {}
    for (const [name, plant] of Object.entries(FORMS)) {
      const b = homeTemp('rp-mform-')
      const keep = sentinel(b)
      const cwd = plant(b)
      const result = await extraRoots(cwd)
      out.manager.forms[name] = { ...result, sentinel: readFileSync(keep, 'utf8') === 'outside\n' }
    }
    out.manager.fullAccess = await extraRoots(mr.wt, 'danger-full-access')
    out.gitRan = existsSync(marker)
    out.realGit = REAL_GIT !== join(bin, 'git')
    return out
  },

  async registry() {
    const { parseRegistry, emptyRegistry } = await load('runtime-protocol.js')
    const id = 'rt1_11111111-1111-4111-8111-111111111111'
    const v4record = { v: 4, id, cwd: '/w', createdAt: '2026-11-01T00:00:00.000Z', state: 'in-use', process: null, services: {} }
    const attempt = (value) => { try { return { ok: parseRegistry(value) } } catch (error) { return { error: error.message } } }
    const v5 = { v: 5, runtimes: { [id]: v4record }, bindings: {}, services: {} }
    const v6 = (record) => ({ v: 6, runtimes: { [id]: record }, bindings: {}, services: {} })
    return {
      fromV5: attempt(v5),
      v6Full: attempt(v6({ ...v4record, v: 5, sandbox: 'danger-full-access' })),
      v6ReadOnly: attempt(v6({ ...v4record, v: 5, sandbox: 'read-only' })),
      v6Unknown: attempt(v6({ ...v4record, v: 5, sandbox: 'full' })),
      v6Missing: attempt(v6({ ...v4record, v: 5 })),
      v6OldRecord: attempt(v6(v4record)),
      v5WithSandbox: attempt({ ...v5, runtimes: { [id]: { ...v4record, sandbox: 'workspace-write' } } }),
      v7: attempt({ ...v6({ ...v4record, v: 5, sandbox: 'workspace-write' }), v: 7 }),
      empty: emptyRegistry().v,
    }
  },

  async create() {
    const out = {}
    for (const [label, mode] of [['readOnly', 'read-only'], ['unknown', undefined]]) {
      const { m, policies, store } = await manager({ s: mode })
      const cwd = temp('rp-cwd-')
      m.ensureSession('s', cwd)
      out[label] = { error: await m.create('s').then(() => null, error => `${error.code}: ${error.message}`), runtimes: Object.keys(store().runtimes).length, confined: policies.length }
      m.dispose()
    }
    // danger-full-access: no confine; the runtime command itself is spawned (here a script that leaves a mark).
    const bin = temp('rp-py-')
    const mark = join(bin, 'started')
    writeFileSync(join(bin, 'python'), `#!/bin/sh\necho "$@" > '${mark}'\nexit 1\n`)
    chmodSync(join(bin, 'python'), 0o755)
    // The identity lookup waits for the script's mark, then reports it gone, so create stops there.
    const waitMark = async () => {
      for (let i = 0; i < 40 && !existsSync(mark); i += 1) await new Promise(resolve => setTimeout(resolve, 50))
      return { kind: 'gone' }
    }
    const { m, policies, store } = await manager({ s: 'danger-full-access' }, join(bin, 'python'), waitMark)
    const cwd = temp('rp-cwd-')
    m.ensureSession('s', cwd)
    const error = await m.create('s').then(() => null, error => error.message)
    const records = Object.values(store().runtimes)
    out.fullAccess = { confined: policies.length, spawned: existsSync(mark) && readFileSync(mark, 'utf8').includes('server.py'), sandbox: records[0]?.sandbox ?? null, failed: error !== null }
    m.dispose()
    // workspace-write: confine is called with workspace-write and the record says so.
    const ws = await manager({ s: 'workspace-write' })
    ws.m.ensureSession('s', cwd)
    await ws.m.create('s').catch(() => undefined)
    out.workspaceWrite = { confined: ws.policies.length, mode: ws.policies[0]?.mode ?? null, sandbox: Object.values(ws.store().runtimes)[0]?.sandbox ?? null }
    ws.m.dispose()
    // The scan process keeps its own rule whatever the sessions' modes are.
    const scan = await manager({ s: 'danger-full-access' })
    await scan.m.addService('svc', 'http://127.0.0.1:9/mcp', []).catch(() => undefined)
    const policy = scan.policies[0]
    out.scan = policy === undefined ? null : { mode: policy.mode, extra: policy.additionalWritableRoots }
    scan.m.dispose()
    return out
  },

  async admission() {
    const { RuntimeManager } = await load('runtime-manager.js')
    const id = (n) => `rt1_${String(n).repeat(8)}-1111-4111-8111-111111111111`
    const record = (n, state, sandbox) => ({ v: 5, id: id(n), cwd: '/w', createdAt: '2026-11-01T00:00:00.000Z', state, process: null, services: {}, sandbox })
    const services = { svc: { v: 3, kind: 'url', name: 'svc', url: 'http://h/mcp', headers: [], registrationId: 'sr1_11111111-1111-4111-8111-111111111111', addedAt: '2026-11-01T00:00:00.000Z', scan: { at: '2026-11-01T00:00:00.000Z', ok: true, digest: 'a'.repeat(64), functions: 1, title: null, version: null } } }
    const state = {
      v: 6,
      runtimes: {
        [id(1)]: record(1, 'in-use', 'workspace-write'),
        [id(2)]: record(2, 'new', 'workspace-write'),
        [id(3)]: record(3, 'dead', 'workspace-write'),
        [id(4)]: record(4, 'in-use', 'workspace-write'),
        [id(5)]: record(5, 'in-use', 'danger-full-access'),
      },
      bindings: {
        a: { v: 2, sessionId: 'a', runtimeId: id(1), pending: [] },
        dead: { v: 2, sessionId: 'dead', runtimeId: id(3), pending: [] },
        gone: { v: 2, sessionId: 'gone', runtimeId: id(4), pending: [] },
        same: { v: 2, sessionId: 'same', runtimeId: id(5), pending: [] },
      },
      services,
    }
    const modes = { a: 'danger-full-access', none: 'danger-full-access', dead: 'danger-full-access', same: 'danger-full-access' }
    const store = { snapshot: () => state, async mutate(fn) { return fn(state) } }
    const m = new RuntimeManager(store, { async confine() { throw new Error('not used') } }, NO_CREDENTIALS, {
      python: 'unused', scriptPath: 'unused', identityScriptPath: 'unused',
      dshHome: temp('rp-home-'), socketRoot: socketTemp(), sessionMode: s => modes[s],
      identityLookup: async () => ({ kind: 'gone' }),
    })
    m.connect = async () => { throw Object.assign(new Error('unreachable in this test'), { code: 'EACCES' }) }
    m.isDeadConnect = () => false
    const list = Object.fromEntries((await m.list()).map(s => [s.id, { sandbox: s.sandbox, permissionChanged: s.permissionChanged, stale: s.staleServices }]))
    const run = async (sessionId) => (await m.execute(sessionId, 'x = 1', new AbortController().signal, 2048)).outcome
    // Busy: an execution this host started is in flight on the mismatched runtime.
    m.handle(state.runtimes[id(1)]).inFlight = 'ex1_11111111-1111-4111-8111-111111111111'
    const out = {
      list: { inUse: list[id(1)], fresh: list[id(2)], dead: list[id(3)], notLive: list[id(4)], same: list[id(5)] },
      noSelection: await run('none'),
      deadFirst: await run('dead'),
      permissionBeforeBusy: await run('a'),
    }
    modes.a = 'workspace-write'
    out.backToBusy = await run('a')
    out.listAfterSwitchBack = (await m.list()).find(s => s.id === id(1)).permissionChanged
    m.dispose()
    return out
  },

  async texts() {
    const { renderCellResult } = await load('finalize.js')
    const text = sandbox => renderCellResult({}, { outputs: [], outcome: { kind: 'permission_changed', sandbox } }).map(b => b.text).join('')
    const registrations = []
    globalThis.window = { __ModuleLoader__: { load(registration) { registrations.push(registration) } } }
    await import(pathToFileURL(join(root, 'dist', 'client.js')).href)
    const react = { createElement: (type, props) => ({ type, props }), useState: v => [v, () => {}], useEffect: () => {}, useRef: v => ({ current: v }), useId: () => ':r0:' }
    const bundle = registrations[0].factory(id => {
      if (id === 'react') return react
      if (id === 'react-dom') return { createPortal: child => child }
      if (id === '@deepseek-ai/dsh-client-ui-primitives') return { CodeBlock() {}, MarkdownText() {}, IconSettingsOutlineRegular() {}, useDismissOnOutsidePointer() {} }
      throw new Error(`unexpected external ${id}`)
    })
    const view = { known: true, current: 'rt1_x', permission: { mode: 'danger-full-access', sandbox: 'workspace-write' }, stale: ['svc'] }
    return {
      workspace: text('workspace-write'),
      full: text('danger-full-access'),
      unknownSandbox: renderCellResult({}, { outputs: [], outcome: { kind: 'permission_changed', sandbox: 'read-only' } }).map(b => b.text).join(''),
      both: bundle.composerNotices(view),
      permissionOnly: bundle.composerNotices({ ...view, stale: [] }),
      none: bundle.composerNotices({ ...view, permission: null, stale: [] }),
      unselected: bundle.composerNotices({ ...view, current: null }),
    }
  },
}

let result
try {
  result = await scenarios[scenario]()
} finally {
  for (const dir of made) rmSync(dir, { recursive: true, force: true })
}
process.stdout.write(`${JSON.stringify(result)}\n`, () => process.exit(0))
