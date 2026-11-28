/**
 * runtime-quick-bind scenarios the unit tests drive: the selection stream's
 * per-session events and the model notices around bind, stop, rebind and a
 * failed selection. A stand-in registry store and connection keep it offline.
 */

import { join } from 'node:path'
import { pathToFileURL } from 'node:url'

const PLUGIN = process.env.F15_PLUGIN_ROOT
const load = name => import(pathToFileURL(join(PLUGIN, 'dist', name)).href)
const NO_CREDENTIALS = {
  async readRecord() { return undefined },
  async modifyRecord(_key, mutate) { return mutate(undefined) },
  async deleteRecord() {},
}

export async function lifecycle() {
  const { RuntimeManager } = await load('runtime-manager.js')
  const { renderNotice } = await load('runtime-notice.js')

  const rt = (id, cwd) => ({
    v: 4,
    id,
    cwd,
    createdAt: '2026-01-01T00:00:00.000Z',
    state: 'new',
    process: { pid: process.pid, uid: process.getuid(), startSec: '0', startUsec: 0 },
    services: {},
  })
  const a = 'rt1_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
  const b = 'rt1_bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
  const c = 'rt1_cccccccc-cccc-4ccc-8ccc-cccccccccccc'
  let state = {
    v: 5,
    runtimes: { [a]: rt(a, '/work/s1'), [b]: rt(b, '/work/s1'), [c]: rt(c, '/work/s3') },
    // s3 was bound before and its runtime died: the failure notice is queued,
    // and the next successful selection is a rebind, not a first binding.
    bindings: {
      s3: {
        v: 2,
        sessionId: 's3',
        runtimeId: null,
        pending: [{ v: 2, id: 'rn1_11111111-1111-4111-8111-111111111111', reason: 'crashed', previous: c, current: null, variables: null }],
      },
    },
    services: {},
  }
  const store = {
    snapshot: () => state,
    async mutate(fn) { state = fn(state); return state },
  }
  const manager = new RuntimeManager(store, { async confine() { throw new Error('unused') } }, NO_CREDENTIALS, {
    python: 'unused',
    scriptPath: 'unused',
    identityScriptPath: 'unused',
    dshHome: '/rqb/home',
    socketRoot: '/rqb',
    sessionCwd: sessionId => (sessionId === 's3' ? '/work/s3' : '/work/s1'),
    identityLookup: async () => ({ kind: 'gone' }),
  })
  const status = { state: 'idle', executionId: null, processGroupId: 1, jobs: [], ended: [] }
  // The selection and notice logic under test needs no runtime process: the
  // handle is a stand-in and the connection never opens a socket.
  manager.handle = record => ({ id: record.id, cwd: record.cwd, dir: '/rqb/dir', socketPath: '/rqb/s.sock', launcher: { append() {} } })
  manager.connect = async target => { target.connection = { async status() { return status } } }

  const selection = []
  const runtimes = []
  manager.subscribeSelection((sessionId, current) => selection.push([sessionId, current]))
  manager.subscribeRuntimes(() => runtimes.push('changed'))

  const attempt = async operation => {
    try { await operation(); return 'ok' } catch (error) { return error instanceof Error ? error.message : String(error) }
  }
  const pending = sessionId => (state.bindings[sessionId]?.pending ?? []).map(notice => ({
    reason: notice.reason,
    variables: notice.variables,
    previous: notice.previous,
    current: notice.current,
    text: renderNotice(notice),
  }))

  const attempts = {}
  attempts.first = await attempt(() => manager.select('s1', a, null, false))
  const afterFirst = { selection: [...selection], pending: pending('s1') }
  attempts.same = await attempt(() => manager.select('s1', a, a, false))
  const afterSame = { selection: [...selection], pending: pending('s1') }
  attempts.stop = await attempt(() => manager.stop(a))
  const afterStop = { selection: [...selection], pending: pending('s1'), runtimeId: state.bindings.s1?.runtimeId ?? null }
  attempts.rebind = await attempt(() => manager.select('s1', b, null, false))
  const afterRebind = { selection: [...selection], pending: pending('s1') }
  // A row that fails must change nothing and tell the model nothing.
  const beforeFailed = JSON.parse(JSON.stringify(state.bindings))
  attempts.failed = await attempt(() => manager.select('s2', c, null, false))
  const afterFailed = {
    selection: [...selection],
    unchanged: JSON.stringify(beforeFailed) === JSON.stringify(state.bindings),
    hasBinding: state.bindings.s2 !== undefined,
  }
  // A session that was bound before (crashed) is a rebind, not a first binding.
  attempts.afterCrash = await attempt(() => manager.select('s3', c, null, false))
  const afterCrash = { selection: [...selection], pending: pending('s3') }
  manager.dispose()

  return { attempts, afterFirst, afterSame, afterStop, afterRebind, afterFailed, afterCrash, runtimes: runtimes.length }
}

/**
 * R7: the ready item and the queued changes must be ordered. A change that
 * lands between the subscribe and the first pull must arrive as a second item,
 * never be read back as the first one.
 */
export async function streamRace() {
  const { selectionStream } = await import(pathToFileURL(join(PLUGIN, 'dist', 'selection-stream.js')).href)
  const a = 'rt1_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
  const b = 'rt1_bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
  const listeners = new Set()
  const controller = new AbortController()
  let current = a
  const iterator = selectionStream('s1', controller.signal, (listener) => {
    listeners.add(listener)
    // The change lands after the subscribe and before the consumer's first item
    // arrives: a microtask, so it is the same tick as the subscribe.
    queueMicrotask(() => {
      current = b
      for (const one of listeners) one('s1', b)
    })
    return () => { listeners.delete(listener) }
  }, () => current)[Symbol.asyncIterator]()
  const first = await iterator.next()
  const second = await iterator.next()
  controller.abort()
  await iterator.next()
  return { first: first.value, second: second.value }
}

/**
 * The wrapper's "stop them too" request: every bound runtime is stopped through
 * the same path the panel uses, so the registry records dead runtimes with
 * cleared bindings and nothing is queued for the model.
 */
export async function stopAllLive() {
  const { RuntimeManager } = await load('runtime-manager.js')
  const rt = (id, cwd, state) => ({
    v: 4,
    id,
    cwd,
    createdAt: '2026-01-01T00:00:00.000Z',
    state,
    process: { pid: process.pid, uid: process.getuid(), startSec: '0', startUsec: 0 },
    services: {},
  })
  const one = 'rt1_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
  const two = 'rt1_bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
  const free = 'rt1_cccccccc-cccc-4ccc-8ccc-cccccccccccc'
  let state = {
    v: 5,
    runtimes: { [one]: rt(one, '/work/s1', 'in-use'), [two]: rt(two, '/work/s2', 'in-use'), [free]: rt(free, '/work/s1', 'new') },
    bindings: {
      s1: { v: 2, sessionId: 's1', runtimeId: one, pending: [] },
      s2: { v: 2, sessionId: 's2', runtimeId: two, pending: [] },
    },
    services: {},
  }
  const store = { snapshot: () => state, async mutate(fn) { state = fn(state); return state } }
  const manager = new RuntimeManager(store, { async confine() { throw new Error('unused') } }, NO_CREDENTIALS, {
    python: 'unused',
    scriptPath: 'unused',
    identityScriptPath: 'unused',
    dshHome: '/rqb/home',
    socketRoot: '/rqb',
    sessionCwd: id => `/work/${id}`,
    identityLookup: async () => ({ kind: 'gone' }),
  })
  const status = { state: 'idle', executionId: null, processGroupId: 1, jobs: [], ended: [] }
  manager.handle = record => ({ id: record.id, cwd: record.cwd, dir: '/rqb/dir', socketPath: '/rqb/s.sock', launcher: { append() {} } })
  manager.connect = async target => { target.connection = { async status() { return status } } }
  const result = await manager.stopAllLive()
  const after = JSON.parse(JSON.stringify(state))
  manager.dispose()
  return {
    stopped: result.stopped.slice().sort(),
    failed: result.failed,
    states: { one: after.runtimes[one].state, two: after.runtimes[two].state, free: after.runtimes[free].state },
    bindings: { s1: after.bindings.s1.runtimeId, s2: after.bindings.s2.runtimeId },
    notices: [after.bindings.s1.pending.length, after.bindings.s2.pending.length],
  }
}

/**
 * A loaded session whose policy cannot answer must be refused without reading
 * its stored log: the log is the cold session's source only.
 */
export async function loadedSessionWithoutPolicy() {
  const { RuntimeManager } = await load('runtime-manager.js')
  let logOpened = 0
  let resolveCalls = 0
  const manager = new RuntimeManager(
    { snapshot: () => ({ v: 5, runtimes: {}, bindings: {}, services: {} }), async mutate(fn) { return fn({ v: 5, runtimes: {}, bindings: {}, services: {} }) } },
    { async confine() { throw new Error('unused') } },
    NO_CREDENTIALS,
    {
      python: 'unused',
      scriptPath: 'unused',
      identityScriptPath: 'unused',
      dshHome: '/rqb/home',
      socketRoot: '/rqb',
      sessionCwd: () => '/work/loaded',
      sessionLoaded: () => true,
      sessionMode: () => undefined,
      sessionModeResolve: async () => { resolveCalls += 1; logOpened += 1; return 'workspace-write' },
    },
  )
  let message = 'created'
  try { await manager.create('s-loaded') } catch (error) { message = error instanceof Error ? error.message : String(error) }
  manager.dispose()
  return { message, resolveCalls, logOpened }
}
