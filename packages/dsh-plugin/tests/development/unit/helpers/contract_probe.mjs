// Contract checks for the v2 boundary modules. The Python unit test builds the
// four modules with the target TypeScript compiler into a temporary directory
// and passes it as F15_CONTRACT_DIST, so no build artifact enters the tree.
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'

const dist = process.env.F15_CONTRACT_DIST
if (!dist) throw new Error('F15_CONTRACT_DIST is required')
const load = async (name) => import(pathToFileURL(join(dist, name)).href)
const attempt = (fn) => {
  try {
    fn()
    return 'accepted'
  } catch (error) {
    return error instanceof Error ? error.message : String(error)
  }
}

const runtimeId = 'rt1_12345678-1234-4123-8123-123456789abc'
const otherRuntimeId = 'rt1_87654321-4321-4123-8123-876543210fed'
const executionId = 'ex1_87654321-4321-4123-8123-123456789abc'
const noticeId = 'rn1_12345678-1234-4123-8123-123456789abc'
const unregisteredRuntimeId = 'rt1_abcdef12-3456-4abc-8def-123456789abc'

const protocol = await load('runtime-protocol.js')
const notice = await load('runtime-notice.js')
const registry = await load('runtime-registry.js')
const descriptor = await load('remote-descriptor.js')

const identity = { pid: 4321, uid: 501, startSec: '1700000000', startUsec: 123456 }
const record = (id, state = 'new', process = identity) => ({
  v: 2, id, cwd: '/work', createdAt: '2026-01-01T00:00:00.000Z', state, process,
})
const noticeV2 = (reason = 'selected', previous = null, current = runtimeId) => ({
  v: 2, id: noticeId, reason, previous, current, variables: 'empty',
})

const validRegistry = {
  v: 2,
  runtimes: { [runtimeId]: record(runtimeId), [otherRuntimeId]: record(otherRuntimeId, 'dead', null) },
  bindings: {
    s1: { v: 2, sessionId: 's1', runtimeId, pending: [noticeV2()] },
    s2: { v: 2, sessionId: 's2', runtimeId: null, pending: [] },
  },
}

// Registry ------------------------------------------------------------------
const registryResult = {
  valid: attempt(() => protocol.parseRegistry(validRegistry)),
  nullBinding: (() => {
    try {
      const parsed = protocol.parseRegistry(validRegistry)
      return parsed.bindings.s2 === undefined ? 'missing' : parsed.bindings.s2.runtimeId
    } catch (error) {
      return error instanceof Error ? error.message : String(error)
    }
  })(),
  duplicateBinding: attempt(() => protocol.parseRegistry({
    ...validRegistry,
    bindings: {
      s1: { v: 2, sessionId: 's1', runtimeId, pending: [] },
      s2: { v: 2, sessionId: 's2', runtimeId, pending: [] },
    },
  })),
  version1: attempt(() => protocol.parseRegistry({ v: 1, runtimes: {}, bindings: {} })),
  unknownField: attempt(() => protocol.parseRegistry({ ...validRegistry, extra: true })),
  unknownState: attempt(() => protocol.parseRegistry({
    ...validRegistry,
    runtimes: { [runtimeId]: record(runtimeId, 'idle') },
  })),
  badProcess: attempt(() => protocol.parseRegistry({
    ...validRegistry,
    runtimes: { [runtimeId]: record(runtimeId, 'new', { ...identity, startUsec: 1000000 }) },
  })),
  unregisteredBinding: attempt(() => protocol.parseRegistry({
    ...validRegistry,
    bindings: { s1: { v: 2, sessionId: 's1', runtimeId: unregisteredRuntimeId, pending: [] } },
  })),
  v1Notice: attempt(() => protocol.parseRegistry({
    ...validRegistry,
    bindings: { s1: { v: 2, sessionId: 's1', runtimeId, pending: [{ ...noticeV2(), v: 1 }] } },
  })),
}

// Notices -------------------------------------------------------------------
const noticeTexts = {}
for (const reason of ['selected', 'switched', 'crashed', 'stopped']) {
  noticeTexts[reason] = notice.noticeText(noticeV2(reason, reason === 'selected' ? null : otherRuntimeId, reason === 'selected' ? runtimeId : null))
}
const rendered = notice.renderNotice(noticeV2())
const renderedMessage = notice.noticeMessage(noticeV2())
const noticeNullVariables = (() => {
  try {
    return protocol.parseNotice({ ...noticeV2('crashed'), variables: null })
  } catch (error) {
    return { error: error.message }
  }
})()
const noticeBadVariables = (() => {
  try {
    return protocol.parseNotice({ ...noticeV2(), variables: 'gone' })
  } catch (error) {
    return { error: error.message }
  }
})()
const noticeResult = {
  nullVariables: noticeNullVariables,
  badVariables: noticeBadVariables,
  texts: noticeTexts,
  header: rendered.startsWith('WATT_CODE_RUNTIME_NOTICE_V2\n'),
  source: renderedMessage.source.kind,
  bytes: Buffer.byteLength(rendered, 'utf8'),
  roundTrip: notice.parseNoticeMessage(rendered)?.id ?? 'missing',
  version1: attempt(() => protocol.parseNotice({ ...noticeV2(), v: 1 })),
  unknownReason: attempt(() => protocol.parseNotice({ ...noticeV2(), reason: 'created' })),
  variables: attempt(() => protocol.parseNotice({ ...noticeV2(), variables: 'existing' })),
  nullCurrent: attempt(() => protocol.parseNotice(noticeV2('stopped', otherRuntimeId, null))),
}

// Management requests -------------------------------------------------------
const management = {
  list: attempt(() => protocol.parseManagementRequest({ v: 2, method: 'list' })),
  create: attempt(() => protocol.parseManagementRequest({ v: 2, method: 'create', sessionId: 's1' })),
  createWithoutSession: attempt(() => protocol.parseManagementRequest({ v: 2, method: 'create' })),
  select: attempt(() => protocol.parseManagementRequest({
    v: 2, method: 'select', sessionId: 's1', runtimeId, expectedCurrent: otherRuntimeId, discardConfirmed: true,
  })),
  selectNullExpected: attempt(() => protocol.parseManagementRequest({
    v: 2, method: 'select', sessionId: 's1', runtimeId, expectedCurrent: null, discardConfirmed: false,
  })),
  selectWithoutConfirm: attempt(() => protocol.parseManagementRequest({
    v: 2, method: 'select', sessionId: 's1', runtimeId, expectedCurrent: null,
  })),
  selectBadConfirm: attempt(() => protocol.parseManagementRequest({
    v: 2, method: 'select', sessionId: 's1', runtimeId, expectedCurrent: null, discardConfirmed: 'yes',
  })),
  stop: attempt(() => protocol.parseManagementRequest({ v: 2, method: 'stop', runtimeId })),
  restart: attempt(() => protocol.parseManagementRequest({ v: 2, method: 'restart', runtimeId })),
}

// Management replies and summaries -----------------------------------------
const summary = {
  id: runtimeId, cwd: '/work', sessionId: 's1', state: 'in-use', availability: 'idle', activeExecutionId: null,
  jobs: [], commandsLogPath: '/work/.runtime/commands.log', staleServices: [], sandbox: 'workspace-write', permissionChanged: null,
}
const summaryResult = {
  ok: attempt(() => protocol.parseRuntimeSummary(summary)),
  badAvailability: attempt(() => protocol.parseRuntimeSummary({ ...summary, availability: 'stopped' })),
  deadNullState: attempt(() => protocol.parseRuntimeSummary({
    ...summary, state: 'dead', availability: null, sessionId: null,
  })),
}
const replies = {
  list: attempt(() => protocol.parseManagementReply({ v: 2, ok: true, value: [summary] })),
  null: attempt(() => protocol.parseManagementReply({ v: 2, ok: true, value: null })),
  newCodes: attempt(() => [
    'NOT_NEW', 'SELECTION_CHANGED', 'CONFIRM_REQUIRED', 'NO_SELECTION',
  ].map(code => protocol.parseManagementReply({ v: 2, ok: false, code, message: 'x' }))),
  unknownCode: attempt(() => protocol.parseManagementReply({ v: 2, ok: false, code: 'NOPE', message: 'x' })),
  badSummary: attempt(() => protocol.parseManagementReply({
    v: 2, ok: true, value: [{ ...summary, state: 'idle' }],
  })),
}

// Cell outcomes -------------------------------------------------------------
const outcomes = ['ok', 'interrupted', 'busy', 'no_selection', 'runtime_unavailable', 'dead_not_executed', 'dead_during_execution']
const outcomeKind = (value) => {
  try {
    return protocol.parseCellResult(value).outcome.kind
  } catch (error) {
    return error instanceof Error ? error.message : String(error)
  }
}
const cell = {
  accepted: attempt(() => outcomes.map(kind => protocol.parseCellResult({ outputs: [], outcome: { kind } }).outcome.kind)),
  kinds: outcomes.map(kind => outcomeKind({ outputs: [], outcome: { kind } })),
  modelError: outcomeKind({ outputs: [], outcome: { kind: 'model_error', traceback: 'x' } }),
  internalError: outcomeKind({ outputs: [], outcome: { kind: 'internal_error', runtimeId, executionId } }),
  stopped: outcomeKind({ outputs: [], outcome: { kind: 'stopped' } }),
  rebuilt: outcomeKind({ outputs: [], outcome: { kind: 'rebuilt_not_executed' } }),
}

const selection = {
  valid: attempt(() => protocol.parseSelectionChanged({ v: 1, sessionId: 's1', current: null })),
  badVersion: attempt(() => protocol.parseSelectionChanged({ v: 2, sessionId: 's1', current: null })),
  badSession: attempt(() => protocol.parseSelectionChanged({ v: 1, sessionId: '', current: null })),
  badCurrent: attempt(() => protocol.parseSelectionChanged({ v: 1, sessionId: 's1', current: 'x' })),
}

const descriptorInfo = descriptor.manageDescriptor()
const descriptorResult = {
  id: descriptorInfo.id,
  namespace: descriptorInfo.namespace,
  method: descriptorInfo.method,
  service: descriptorInfo.service,
  rejectsV1Select: attempt(() => descriptorInfo.parameters[0].codec.create().parse({
    v: 2, method: 'select', sessionId: 's1', runtimeId,
  })),
  acceptsV2Select: attempt(() => descriptorInfo.parameters[0].codec.create().parse({
    v: 2, method: 'select', sessionId: 's1', runtimeId, expectedCurrent: null, discardConfirmed: true,
  })),
}

process.stdout.write(`${JSON.stringify({
  registry: registryResult,
  notice: noticeResult,
  management,
  replies,
  cell,
  summary: summaryResult,
  selection,
  domain: { name: registry.RUNTIME_DOMAIN_NAME, version: registry.RUNTIME_DOMAIN_VERSION },
  descriptor: descriptorResult,
})}\n`)
