// Node-side checks for the built plugin modules. The Python test files call
// this helper with a scenario name and assert on the returned JSON, keeping the
// project's single Python test entry in charge of selection and reporting.
import { mkdtempSync, rmSync, writeFileSync, openSync, closeSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'

const root = process.env.F15_PLUGIN_ROOT
const scenario = process.argv[2]
if (!root) throw new Error('F15_PLUGIN_ROOT is required')
const load = (name) => import(pathToFileURL(join(root, 'dist', name)).href)
const bytes = (value) => Buffer.byteLength(value, 'utf8')
/** These scenarios register no services; the manager never touches credentials. */
/** Temporary directories the scenario makes; removed after it, pass or fail. */
const made = []
const temp = (prefix) => { const dir = mkdtempSync(join(tmpdir(), prefix)); made.push(dir); return dir }
const NO_CREDENTIALS = { async readRecord() { throw new Error('not used') }, async modifyRecord() { throw new Error('not used') }, async deleteRecord() { throw new Error('not used') } }

const scenarios = {
  async finalize() {
    const { renderCellResult, finalizeContent, rememberExecution, capPlainText } = await load('finalize.js')
    const runtimeId = 'rt1_12345678-1234-4123-8123-123456789abc'
    const executionId = 'ex1_87654321-4321-4123-8123-123456789abc'
    const exec = {}
    rememberExecution(exec, { runtimeId, executionId })
    const ok = renderCellResult(exec, {
      outputs: [{ text: 'A'.repeat(1200) }, { text: '中'.repeat(800) }, { text: 'B'.repeat(50) }],
      outcome: { kind: 'ok' },
    }).map(block => block.text).join('')
    const internal = renderCellResult(exec, {
      outputs: [{ text: 'before' }],
      outcome: { kind: 'internal_error', runtimeId, executionId },
    }).map(block => block.text).join('')
    const wrongIdentity = renderCellResult(exec, {
      outputs: [],
      outcome: { kind: 'internal_error', runtimeId, executionId: 'ex1_00000000-0000-4000-8000-000000000000' },
    }).map(block => block.text).join('')
    const malformed = finalizeContent(exec, { value: { nope: true } }).map(block => block.text).join('')
    const complete = capPlainText('X'.repeat(5000)).map(block => block.text).join('')
    return {
      ok,
      okBytes: bytes(ok),
      internal,
      internalBytes: bytes(internal),
      wrongIdentity,
      malformed,
      completeBytes: bytes(complete),
    }
  },

  async assembly() {
    const { renderCellResult, rememberResultLimit } = await load('finalize.js')
    const render = (limit, outputs, outcome = { kind: 'ok' }) => {
      const exec = {}
      rememberResultLimit(exec, limit)
      return renderCellResult(exec, { outputs: outputs.map(text => ({ text })), outcome })
        .map(block => block.text).join('')
    }
    const info = '🔵 [INFO] '
    const fits = render(2048, [`${info}${'b'.repeat(1980)}`, `${info}ok`])
    const full = render(2048, ['x'.repeat(2048), 'ok'])
    const stops = render(2048, ['a'.repeat(1000), 'b'.repeat(1100), 'c'])
    const interrupted = render(2048, ['x'.repeat(2048)], { kind: 'interrupted' })
    const traceback = render(2048, ['y'.repeat(100)], { kind: 'model_error', traceback: 'T'.repeat(2000) })
    const tracebackOnly = render(2048, ['y'], { kind: 'model_error', traceback: 'T'.repeat(3000) })
    const exact = render(2048, ['a'.repeat(1000), 'b'.repeat(1047)])
    const wide = render(2048, ['中'.repeat(1000)])
    const insideNote = render(2048, [`${'z'.repeat(2020)}\n[truncated by show_to_llm: 2020 of 9000 bytes]`, 'ok'])
    const tiny = render(2048, ['q'.repeat(2048), 'r', 's', 't'])
    const many = Array.from({ length: 8000 }, (_, index) => `${info}${String(index).padStart(4, '0')}`)
    const started = performance.now()
    const manyText = render(262144, many)
    const manyMs = performance.now() - started
    return {
      fits, fitsBytes: bytes(fits),
      full, fullBytes: bytes(full),
      stops,
      interrupted,
      traceback,
      tracebackOnly,
      exact,
      wide,
      insideNote,
      tiny,
      manyCount: manyText.split('\n').length,
      manyMs,
    }
  },

  async unshown() {
    // system-prompt AC-4: UNSHOWN_TEXT is the last line, outside the result limit.
    const { renderCellResult, rememberResultLimit, UNSHOWN_TEXT } = await load('finalize.js')
    const render = (value) => {
      const exec = {}
      rememberResultLimit(exec, 2048)
      return renderCellResult(exec, value).map(block => block.text).join('')
    }
    const cell = (outputs, outcome, extra = {}) => ({ outputs: outputs.map(text => ({ text })), outcome, ...extra })
    const flag = { unshown: true }
    return {
      text: UNSHOWN_TEXT,
      ok: render(cell([], { kind: 'ok' }, flag)),
      shown: render(cell(['a'], { kind: 'ok' }, flag)),
      absent: render(cell(['a'], { kind: 'ok' })),
      error: render(cell(['a'], { kind: 'model_error', traceback: 'T' }, flag)),
      interrupted: render(cell([], { kind: 'interrupted' }, flag)),
      over: render(cell(['x'.repeat(2048), 'y'], { kind: 'ok' }, flag)),
      busy: render(cell([], { kind: 'busy' }, flag)),
      noSelection: render(cell([], { kind: 'no_selection' }, flag)),
      isFalse: render(cell(['a'], { kind: 'ok' }, { unshown: false })),
      isString: render(cell(['a'], { kind: 'ok' }, { unshown: 'yes' })),
    }
  },

  async notice() {
    const { renderNotice, noticeMessage, parseNoticeMessage } = await load('runtime-notice.js')
    const notice = {
      v: 2,
      id: 'rn1_12345678-1234-4123-8123-123456789abc',
      reason: 'selected',
      previous: null,
      current: 'rt1_12345678-1234-4123-8123-123456789abc',
      variables: 'empty',
    }
    const text = renderNotice(notice)
    const message = noticeMessage(notice)
    return {
      bytes: bytes(text),
      header: text.startsWith('WATT_CODE_RUNTIME_NOTICE_V2\n'),
      source: message.source.kind,
      roundTrip: parseNoticeMessage(text)?.id,
      rejectsUnknown: parseNoticeMessage('WATT_CODE_RUNTIME_NOTICE_V2\n{"v":1,"id":"bad"}\nx') === undefined,
    }
  },

  async registry() {
    const { parseRegistry } = await load('runtime-protocol.js')
    const runtime = (id) => ({ v: 2, id, cwd: '/tmp/x', createdAt: '2026-01-01T00:00:00.000Z', state: 'new', process: null })
    const notice = (id, current) => ({ v: 2, id, reason: 'selected', previous: null, current, variables: 'empty' })
    const a = 'rt1_12345678-1234-4123-8123-123456789abc'
    const b = 'rt1_87654321-4321-4123-8123-123456789abc'
    const n = 'rn1_12345678-1234-4123-8123-123456789abc'
    const valid = { v: 2, runtimes: { [a]: runtime(a), [b]: runtime(b) }, bindings: {
      s1: { v: 2, sessionId: 's1', runtimeId: a, pending: [notice(n, a)] },
    } }
    const failures = {}
    const attempt = (name, value) => {
      try { parseRegistry(value); failures[name] = 'accepted' } catch (error) { failures[name] = error.message }
    }
    attempt('duplicateBinding', { ...valid, bindings: {
      s1: { v: 2, sessionId: 's1', runtimeId: a, pending: [] },
      s2: { v: 2, sessionId: 's2', runtimeId: a, pending: [] },
    } })
    attempt('unknownVersion', { ...valid, v: 1 })
    attempt('unknownField', { ...valid, extra: true })
    return { accepted: parseRegistry(valid).bindings.s1.runtimeId === a, failures }
  },

  async logs() {
    const { readRuntimeLogPage, readLauncherLogPage } = await load('runtime-log.js')
    const dir = temp('f15-log-')
    const runtimeId = 'rt1_12345678-1234-4123-8123-123456789abc'
    const e1 = 'ex1_11111111-1111-4111-8111-111111111111'
    const e2 = 'ex1_22222222-2222-4222-8222-222222222222'
    const e3 = 'ex1_33333333-3333-4333-8333-333333333333'
    const record = (executionId, kind, text) => JSON.stringify({ v: 1, time: '2026-01-01T00:00:00.000Z', runtimeId, executionId, kind, text })
    writeFileSync(join(dir, 'runtime.previous.jsonl'), `${record(null, 'lifecycle', 'started')}\n${record(e1, 'stdout', 'old')}\n`)
    writeFileSync(join(dir, 'runtime.jsonl'), `${record(e2, 'stdout', 'new')}\n${record(e2, 'internal_error', 'boom')}\n`)
    const many = Array.from({ length: 200 }, () => record(e3, 'stdout', 'x'.repeat(400))).join('\n') + '\n'
    writeFileSync(join(dir, 'runtime.jsonl'), many, { flag: 'a' })
    const e1Page = readRuntimeLogPage(dir, runtimeId, e1, null)
    const allPage = readRuntimeLogPage(dir, runtimeId, null, null)
    const e2Page = readRuntimeLogPage(dir, runtimeId, e2, null)
    const page3 = readRuntimeLogPage(dir, runtimeId, e3, null)
    // Follow every cursor of the unfiltered view: each record exactly once, in write order.
    const allPages = [allPage]
    while (allPages.at(-1).nextCursor !== null && allPages.length < 10) {
      allPages.push(readRuntimeLogPage(dir, runtimeId, null, allPages.at(-1).nextCursor))
    }
    writeFileSync(join(dir, 'launcher.jsonl'), `${record(null, 'stderr', 'launcher')}\n`)
    const launcher = readLauncherLogPage(dir, runtimeId, null)
    // A multi-page launcher log also returns each record exactly once.
    const launcherMany = Array.from({ length: 300 }, (_, i) => record(null, 'stderr', `${String(i).padStart(4, '0')}${'x'.repeat(400)}`)).join('\n') + '\n'
    const launcherDir = temp('f15-launcher-')
    writeFileSync(join(launcherDir, 'launcher.jsonl'), launcherMany)
    const launcherTexts = []
    for (let cursor = null, pages = 0; pages < 20; pages++) {
      const page = readLauncherLogPage(launcherDir, runtimeId, cursor)
      launcherTexts.push(...page.records.map(item => item.text.slice(0, 4)))
      cursor = page.nextCursor
      if (cursor === null) break
    }
    rmSync(launcherDir, { recursive: true, force: true })
    // A record whose JSON line outgrows one 16 KiB read (8192 tabs escape to
    // 16384 bytes) must not hide itself or the records after it.
    const longDir = temp('f15-long-')
    writeFileSync(join(longDir, 'runtime.jsonl'), `${record(e1, 'stdout', '\t'.repeat(8192))}\n${record(null, 'lifecycle', 'after')}\n`)
    const longPage = readRuntimeLogPage(longDir, runtimeId, null, null)
    writeFileSync(join(longDir, 'launcher.jsonl'), `${record(null, 'stderr', '\t'.repeat(8192))}\n${record(null, 'stderr', 'after')}\n`)
    const longLauncher = readLauncherLogPage(longDir, runtimeId, null)
    rmSync(longDir, { recursive: true, force: true })
    // A cursor bound to one file generation must fail after that file is replaced.
    const first = page3
    rmSync(join(dir, 'runtime.jsonl'))
    writeFileSync(join(dir, 'runtime.jsonl'), `${record(e2, 'stdout', 'replaced')}\n`)
    let stale
    try { readRuntimeLogPage(dir, runtimeId, e2, first.nextCursor) } catch (error) { stale = error.message }
    rmSync(dir, { recursive: true, force: true })
    return {
      e1: e1Page.records.map(item => item.text),
      e2: e2Page.records.map(item => item.text),
      allFirst: allPage.records.slice(0, 4).map(item => item.text),
      allPages: allPages.length,
      allTotal: allPages.reduce((sum, page) => sum + page.records.length, 0),
      launcher: launcher.records.map(item => item.text),
      launcherPaged: { total: launcherTexts.length, unique: new Set(launcherTexts).size },
      longLine: longPage.records.map(item => [item.kind, item.text.length]),
      longLauncher: longLauncher.records.map(item => item.text.length),
      stale: stale ?? null,
      page3Next: first.nextCursor !== null,
      pageBytes: bytes(JSON.stringify(e2Page.records)),
    }
  },

  async ref() {
    const { formatRef, parseRef } = await load('runtime-protocol.js')
    const runtimeId = 'rt1_12345678-1234-4123-8123-123456789abc'
    const executionId = 'ex1_87654321-4321-4123-8123-123456789abc'
    let invalid
    try { parseRef('12345678/not-an-execution') } catch (error) { invalid = error.message }
    return { ref: formatRef(runtimeId, executionId), parsed: parseRef(formatRef(runtimeId, executionId)), invalid }
  },

  async client() {
    const registrations = []
    globalThis.window = { __ModuleLoader__: { load(registration) { registrations.push(registration) } } }
    await import(pathToFileURL(join(root, 'dist', 'client.js')).href)
    const registration = registrations[0]
    const react = {
      createElement: (type, props) => ({ type, props }),
      useState: value => [value, () => {}],
      useEffect: () => {},
      useRef: value => ({ current: value }),
      useId: () => ':r0:',
    }
    const bundle = registration.factory(id => {
      if (id === 'react') return react
      // DSH shared-table modules (no dsh.client.external needed): the execute_code
      // row and the composer's parameter popover use them.
      if (id === 'react-dom') return { createPortal: child => child }
      if (id === '@deepseek-ai/dsh-client-ui-primitives') {
        return { CodeBlock() {}, MarkdownText() {}, IconSettingsOutlineRegular() {}, useDismissOnOutsidePointer() {} }
      }
      throw new Error(`unexpected external ${id}`)
    })
    const calls = []
    const components = {}
    const tabs = []
    const descriptors = []
    const remote = {
      async $mount(contribution) {
        calls.push(['mount', contribution.package])
        descriptors.push(...contribution.descriptors.map(item => item.method))
      },
      wattCodeRuntime: {
        async manage() { return { ok: true, value: { v: 1, ok: true, value: [] } } },
        async *watchSelection() { yield { v: 1, sessionId: 's1' } },
        async *watchJobs() { yield { v: 1 } },
      },
    }
    const ctx = {
      remote,
      slots: {
        inject(key, callback) { calls.push(['inject', key]); callback(); return () => {} },
        register(options, component) {
          calls.push(['register', options.name, options.key ?? options.id])
          components[options.name] = { options, component }
          return () => {}
        },
      },
      uiConversation: { events: { register(definition) { calls.push(['definition', definition.kind, definition.target]); return () => {} } } },
      sidebarRight: { openTabIn() {} },
      sidebarRightTabs: { register(definition) { tabs.push(definition); calls.push(['tab', definition.kind]); return () => {} } },
      effect(callback, label) { calls.push(['effect', label]); callback() },
      inject(names, callback) {
        calls.push(['ctx.inject', names])
        callback(ctx)
        return Object.assign(Promise.resolve(), { dispose: async () => {} })
      },
    }
    await bundle.apply(ctx)
    const uiInject = calls.find(entry => entry[0] === 'ctx.inject')?.[1] ?? []
    const input = components['conversation.input.left']
    // preset-agnostic R2: the dropdown renders in every session, whatever its preset.
    const render = sessionId => input?.component(input.options.inject(sessionId))
    return {
      id: registration.id,
      inject: bundle.inject,
      calls,
      descriptors,
      tabHasGuide: (tabs[0]?.guide ?? []).length > 0,
      uiInjectsMountedRemote: uiInject.includes('remote.wattCodeRuntime'),
      inputRenders: render('s1') !== null && render('s1') !== undefined,
      hasFactory: typeof registration.factory === 'function',
    }
  },

  async executeRaces() {
    // Two host races the review found, driven with a stand-in connection.
    const { RuntimeManager } = await load('runtime-manager.js')
    const { finalizeContent, rememberExecution } = await load('finalize.js')
    const { realpathSync } = await import('node:fs')
    const runtimeId = 'rt1_11111111-1111-4111-8111-111111111111'
    const record = { v: 5, id: runtimeId, cwd: '/tmp/x', createdAt: '2026-01-01T00:00:00.000Z', state: 'in-use', process: null, services: {}, sandbox: 'workspace-write' }
    const state = { v: 7, runtimes: { [runtimeId]: record }, bindings: { s1: { v: 2, sessionId: 's1', runtimeId, pending: [] } }, services: {}, sessionServices: {} }
    const store = { snapshot() { return state }, async mutate(fn) { return fn(state) } }
    const make = (connection) => {
      const manager = new RuntimeManager(store, { async confine() { throw new Error('not used') } }, NO_CREDENTIALS, {
        python: 'unused', scriptPath: 'unused', identityScriptPath: 'unused',
        dshHome: temp('f15-race-home-'), socketRoot: realpathSync(temp('f15-race-root-')),
        identityLookup: async () => ({ kind: 'gone' }),
      })
      const handle = {}
      manager.admit = async () => ({ kind: 'ready', record, handle })
      manager.connect = async (target) => { target.connection = connection }
      manager.confirmDead = async () => false
      manager.dropConnection = () => {}
      return manager
    }

    // 1. The user cancels while the host is still asking the runtime for its status.
    const calls = []
    const controller = new AbortController()
    const cancelling = make({
      async status() { calls.push('status'); controller.abort(); return { state: 'idle', executionId: null, processGroupId: 1 } },
      execute() { calls.push('execute'); return new Promise(() => {}) },
      async interrupt() { calls.push('interrupt') },
    })
    const cancelled = await cancelling.execute('s1', 'open("f", "a").write("x")', controller.signal, 2048)

    // 2. The code is sent, then the reply is lost and death cannot be proven.
    let sentCode = null
    const losing = make({
      async status() { return { state: 'idle', executionId: null, processGroupId: 1 } },
      execute(executionId, code) { sentCode = code; return Promise.reject(new Error('connection reset')) },
      async interrupt() {},
    })
    const lost = await losing.execute('s1', 'open("f", "a").write("x")', new AbortController().signal, 2048)
    const exec = {}
    if (lost.outcome.kind === 'result_unknown') rememberExecution(exec, { runtimeId: lost.outcome.runtimeId, executionId: lost.outcome.executionId })
    const lostText = finalizeContent(exec, { value: lost }).map(block => block.text).join('')
    cancelling.dispose(); losing.dispose()
    return { calls, cancelled, sentCode, lost, lostText }
  },

  async sweep() {
    const { RuntimeManager } = await load('runtime-manager.js')
    const { mkdirSync, statSync } = await import('node:fs')
    const { createServer } = await import('node:net')
    const { realpathSync } = await import('node:fs')
    const socketRoot = realpathSync(temp('f15-sweep-root-'))
    const dshHome = temp('f15-sweep-home-')
    const runtime = (id, overrides = {}) => ({
      v: 2, id, cwd: '/tmp/x', createdAt: '2026-01-01T00:00:00.000Z', state: 'in-use',
      process: { pid: process.pid, uid: process.getuid(), startSec: '0', startUsec: 0 },
      ...overrides,
    })
    const a = 'rt1_11111111-1111-4111-8111-111111111111'
    const b = 'rt1_22222222-2222-4222-8222-222222222222'
    const d = 'rt1_44444444-4444-4444-8444-444444444444'
    const e = 'rt1_55555555-5555-4555-8555-555555555555'
    const failedPid = 999999
    let state = {
      v: 2,
      runtimes: {
        [a]: runtime(a),
        [b]: runtime(b, { process: null }),
        [d]: runtime(d, { process: { pid: failedPid, uid: process.getuid(), startSec: '0', startUsec: 0 } }),
        [e]: runtime(e, { state: 'dead', process: { pid: 999998, uid: process.getuid(), startSec: '0', startUsec: 0 } }),
      },
      bindings: {
        s1: { v: 2, sessionId: 's1', runtimeId: a, pending: [] },
        s2: { v: 2, sessionId: 's2', runtimeId: b, pending: [] },
        s4: { v: 2, sessionId: 's4', runtimeId: d, pending: [] },
      },
    }
    let mutations = 0
    const store = {
      snapshot() { return state },
      async mutate(fn) { state = fn(state); mutations += 1; return state },
    }
    const events = []
    const manager = new RuntimeManager(store, { async confine() { throw new Error('not used') } }, NO_CREDENTIALS, {
      python: process.env.F15_PYTHON,
      scriptPath: 'unused',
      identityScriptPath: process.env.F15_IDENTITY,
      dshHome,
      socketRoot,
      sweepIntervalMs: 25,
      identityLookup: async (pid) => {
        if (pid === failedPid) return { kind: 'failed', message: 'permission denied' }
        return pid === process.pid
          ? { kind: 'found', identity: { pid, uid: process.getuid(), startSec: '0', startUsec: 0 } }
          : { kind: 'gone' }
      },
    })
    manager.subscribeSelection((sessionId, current) => events.push(sessionId))
    manager.subscribeRuntimes(() => events.push('runtimes'))
    // A live but non-speaking socket with an unqueryable identity must not be
    // declared dead: only an absent/refused socket or a proven-dead identity is.
    const sockets = []
    const fakeServer = createServer(socket => { sockets.push(socket); socket.on('error', () => {}); /* never speaks the protocol */ })
    await new Promise(resolve => fakeServer.listen(join(socketRoot, `${d}.sock`), resolve))
    // The socket file is missing, so both records are dead even though one
    // identity matches. The matching process is this test process, so cleanup
    // must not signal it (the recorded start time differs from the real one).
    await manager.sweepDeadRuntimes()
    const afterFirst = JSON.parse(JSON.stringify(state))
    const failedIdentityState = state.runtimes[d].state
    const failedIdentityBinding = state.bindings.s4.runtimeId
    const serverClosed = await new Promise(resolve => {
      for (const socket of sockets) socket.destroy()
      fakeServer.close(() => { resolve(true) })
    })
    const beforeTimer = mutations
    // A record introduced after the manual sweep must be found by the timer.
    const c = 'rt1_33333333-3333-4333-8333-333333333333'
    state = {
      ...state,
      runtimes: { ...state.runtimes, [c]: runtime(c, { process: null }) },
      bindings: { ...state.bindings, s3: { v: 2, sessionId: 's3', runtimeId: c, pending: [] } },
    }
    manager.startSweep()
    await new Promise(resolve => setTimeout(resolve, 400))
    manager.dispose()
    const afterDispose = mutations
    await new Promise(resolve => setTimeout(resolve, 60))
    const afterWait = mutations
    return {
      afterFirst,
      timerRecord: state.runtimes[c],
      events,
      beforeTimer,
      afterDispose,
      afterWait,
      sweepInterval: 25,
      socketRootMode: statSync(socketRoot).mode & 0o777,
      failedIdentityState,
      deadRetryProcess: state.runtimes[e].process,
      failedIdentityBinding,
      serverClosed,
    }
  },

  async jobsStream() {
    const { jobsStream } = await load('selection-stream.js')
    const { parseJobsChanged } = await load('runtime-protocol.js')
    const listeners = new Set()
    let unsubscribed = 0
    const controller = new AbortController()
    const iterator = jobsStream(controller.signal, (listener) => {
      listeners.add(listener)
      return () => { unsubscribed += 1; listeners.delete(listener) }
    })[Symbol.asyncIterator]()
    const first = await iterator.next()
    for (const listener of listeners) { listener(); listener(); listener() }
    const coalesced = await iterator.next()
    const pendingNext = iterator.next()
    const wokeWithoutChange = await Promise.race([pendingNext.then(() => true), new Promise(resolve => setTimeout(() => resolve(false), 50))])
    for (const listener of listeners) listener()
    const next = await pendingNext
    controller.abort()
    const done = await iterator.next()
    const rejected = [{ v: 2 }, { v: 1, runtimeId: 'x' }, {}, null, 'jobs'].map((value) => {
      try { parseJobsChanged(value); return false } catch { return true }
    })
    return { first: first.value, coalesced: coalesced.value, wokeWithoutChange, next: next.value, done: done.done, unsubscribed, parsed: parseJobsChanged({ v: 1 }), rejected }
  },

  async selectionStream() {
    const { selectionStream } = await load('selection-stream.js')
    const listeners = new Set()
    let unsubscribed = 0
    const controller = new AbortController()
    const a = 'rt1_11111111-1111-4111-8111-111111111111'
    const b = 'rt1_22222222-2222-4222-8222-222222222222'
    const iterator = selectionStream('s1', controller.signal, (listener) => {
      listeners.add(listener)
      return () => { unsubscribed += 1; listeners.delete(listener) }
    }, () => a)[Symbol.asyncIterator]()
    const first = await iterator.next()
    // Two changes of this session are two items, in order, each with its value.
    for (const listener of listeners) { listener('s1', null); listener('s1', b) }
    const toEmpty = await iterator.next()
    const rebound = await iterator.next()
    // Another session's change never wakes this stream.
    const pendingNext = iterator.next()
    for (const listener of listeners) listener('s2', a)
    const otherSessionWoke = await Promise.race([pendingNext.then(() => true), new Promise(resolve => setTimeout(resolve, 50)).then(() => false)])
    for (const listener of listeners) listener('s1', null)
    const third = await pendingNext
    controller.abort()
    const done = await iterator.next()
    const preAborted = new AbortController()
    preAborted.abort()
    const preIterator = selectionStream('s1', preAborted.signal, () => () => {}, () => null)[Symbol.asyncIterator]()
    const preDone = await preIterator.next()
    return {
      first: first.value,
      toEmpty: toEmpty.value,
      rebound: rebound.value,
      otherSessionWoke,
      third: third.value,
      done: done.done,
      preDone: preDone.done,
      unsubscribed,
      firstIsReady: first.value?.v === 1 && first.value?.sessionId === 's1' && first.value?.current === a,
    }
  },

  async identity() {
    const { queryIdentity, killConfirmedGroup } = await load('process-identity.js')
    const { spawn } = await import('node:child_process')
    const child = spawn('/bin/sleep', ['30'], { detached: true, stdio: 'ignore' })
    child.unref()
    const alive = (pid) => { try { process.kill(pid, 0); return true } catch { return false } }
    try {
      const real = await queryIdentity(process.env.F15_PYTHON, process.env.F15_IDENTITY, child.pid)
      if (real.kind !== 'found') throw new Error('identity lookup failed')
      const fake = { ...real.identity, startSec: '0', startUsec: 0 }
      const mismatchKilled = await killConfirmedGroup(process.env.F15_PYTHON, process.env.F15_IDENTITY, fake)
      const aliveAfterMismatch = alive(child.pid)
      const matchedKilled = await killConfirmedGroup(process.env.F15_PYTHON, process.env.F15_IDENTITY, real.identity)
      await new Promise(resolve => setTimeout(resolve, 100))
      const aliveAfterMatch = alive(child.pid)
      return { mismatchKilled, aliveAfterMismatch, matchedKilled, aliveAfterMatch, identity: real.identity }
    } finally {
      try { process.kill(-child.pid, 'SIGKILL') } catch { /* already gone */ }
    }
  },

  async hostGuard() {
    const host = await load('host.js')
    const oldHome = process.env.F15_OLD_HOME
    const attempt = async (home) => {
      if (home === undefined) delete process.env.DSH_HOME
      else process.env.DSH_HOME = home
      try {
        await host.apply({ storageDomain: {}, sandbox: {}, typert: { register() {} } }, { python: '/x', oldHome })
        return 'allowed'
      } catch (error) {
        return error instanceof Error ? error.message : String(error)
      }
    }
    return { oldHome: await attempt(oldHome), unset: await attempt(undefined) }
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
