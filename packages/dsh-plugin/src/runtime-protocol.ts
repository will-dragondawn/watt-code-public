/**
 * F1.5 wire vocabulary shared by the host manager, the runtime process and the
 * client panel.
 *
 * This is the v2 lifecycle. Unknown versions, fields, enum values and malformed ids are
 * rejected, never coerced: a bad registry or frame is an error, not an empty
 * value, and version 1 records are refused instead of migrated.
 */

import type { SwapSettings } from './swap-plan.js'
import { parseSwapSettings } from './swap-plan.js'
import type { SlotInput, SlotsReply } from './prompt-slots-protocol.js'
import { isOrder, parseSlotInputs, parseSlotsReply } from './prompt-slots-protocol.js'
import type { HostOfferListing } from './host-services.js'
import type { ServiceSectionsRecord, ServiceSectionsReply, SessionServiceCopy } from './service-sections-protocol.js'

export type RuntimeId = `rt1_${string}`
export type ExecutionId = `ex1_${string}`
export type JobId = `jb1_${string}`
export type NoticeId = `rn1_${string}`
/** Lifecycle state: created but never selected, bound to one session, or dead. */
export type RuntimeState = 'new' | 'in-use' | 'dead'
/** One observation of a live runtime, not a lifecycle state. */
export type Availability = 'idle' | 'busy' | 'unreachable'
/**
 * Why the model is told a runtime was chosen. `stopped` is no longer produced
 * (R7: an explicit stop is not a model event); it stays readable so a registry
 * written before R7 still opens and its queued notice is delivered once.
 */
export type NoticeReason = 'selected' | 'switched' | 'crashed' | 'stopped'

export interface Notice {
  v: 2
  id: NoticeId
  reason: NoticeReason
  previous: RuntimeId | null
  current: RuntimeId | null
  /**
   * What the notice says about the previous runtime's variables: 'empty' on a
   * first binding, 'lost' when a rebind discarded them, null when the notice
   * reports no variable state at all (a failure). Old stored notices carry a
   * value, so both are read.
   */
  variables: 'empty' | 'lost' | null
}

/** Operating-system identity of one runtime process, recorded at handshake. */
export interface ProcessIdentity {
  pid: number
  uid: number
  startSec: string
  startUsec: number
}

export type RegistrationId = `sr1_${string}`

/** One section of a service's instructions, as the service handed it out (service-instructions R5). */
export interface InstructionSection { id: string, title: string, text: string }

/** The instructions last read from a service. null: the service sends none; error: it sent some that cannot be used (service-instructions R2). */
export type InstructionsState = null | { sections: InstructionSection[] } | { error: string }

/** A section's global defaults, set in the Services tab: where it goes and whether new sessions carry it. order null: not set, the section is copied into no session (service-instructions-prompt R6). */
export interface SectionDefault { order: number | null, include: boolean }

/** One registered URL service and its latest scan (F6.1; headers and registrationId: service-relay; kind: host-services). */
export interface UrlServiceRecord {
  v: 6
  defaultOn: boolean
  kind: 'url'
  /** Also the namespace: `svc.<name>`. */
  name: string
  /** New on every add; a runtime's calls carry the one it was created with. */
  registrationId: RegistrationId
  /** The real service address, used only by the host (relay and scan). */
  url: string
  /** Header names only, as entered; the values live in one credential record per registration. */
  headers: Array<{ name: string }>
  addedAt: string
  scan: ScanState
  instructions: InstructionsState
  /** Section id -> its defaults; an id the service no longer hands out may stay. */
  sectionDefaults: Record<string, SectionDefault>
}

/** A registered host service: answered in the host process by the plugin that offers the name (host-services R5). */
export interface HostServiceRecord {
  v: 6
  defaultOn: boolean
  kind: 'host'
  name: string
  registrationId: RegistrationId
  addedAt: string
  scan: ScanState
  instructions: InstructionsState
  /** Section id -> its defaults; an id the service no longer hands out may stay. */
  sectionDefaults: Record<string, SectionDefault>
}

export type ServiceRecord = UrlServiceRecord | HostServiceRecord

/** A service's latest scan, or null before the first. */
export type ScanState = null
    | { at: string, ok: true, digest: string, functions: number, title: string | null, version: string | null }
    /**
     * digest: what this scan saw, which is service_scan.py's UNUSABLE_CONTRACT
     * for a function list that cannot become a catalog; a scan that could not
     * read the service keeps the previous value.
     */
    | { at: string, ok: false, error: string, digest: string | null }

/** A registered service as the panel sees it: each header's name and whether its value is stored, never the value. */
export type ServiceListing = (Omit<UrlServiceRecord, 'headers'> & { headers: Array<{ name: string, set: boolean }> }) | HostServiceRecord

/** The reply of every service method: the registered services and the host services that can be added (host-services R2). */
export interface ServicesReply { services: ServiceListing[], offers: HostOfferListing[] }

export interface SessionServicesReply {
  services: Array<{ name: string, registrationId: RegistrationId, on: boolean }>
}

/** The write rule a runtime was started under; fixed for its lifetime. */
export type RuntimeSandbox = 'workspace-write' | 'danger-full-access'
/** DSH's three session modes, as resolve() returns them. */
export type SessionSandboxMode = 'read-only' | RuntimeSandbox

export interface RuntimeRecord {
  v: 5
  id: RuntimeId
  cwd: string
  createdAt: string
  state: RuntimeState
  process: ProcessIdentity | null
  /** The services injected when the runtime was created. */
  services: Record<string, { registrationId: RegistrationId, digest: string }>
  sandbox: RuntimeSandbox
}

export interface Binding {
  v: 2
  sessionId: string
  runtimeId: RuntimeId | null
  pending: Notice[]
}

export interface Registry {
  v: 9
  runtimes: Record<RuntimeId, RuntimeRecord>
  bindings: Record<string, Binding>
  services: Record<string, ServiceRecord>
  sessionServices: Record<string, Record<RegistrationId, boolean>>
}

export function allowedServices(runtime: RuntimeRecord, chosen: Record<RegistrationId, boolean> | undefined, services: Record<string, ServiceRecord>): string[] {
  return Object.entries(runtime.services).filter(([name, bound]) => {
    const current = serviceOf(services, name)
    return current !== undefined && current.registrationId === bound.registrationId &&
      (chosen?.[bound.registrationId] ?? current.defaultOn)
  }).map(([name]) => name).sort()
}

/** The registration under a name, reading own keys only: a name like `valueOf` is never an inherited property. */
export function serviceOf(services: Record<string, ServiceRecord>, name: string): ServiceRecord | undefined {
  return Object.hasOwn(services, name) ? services[name] : undefined
}

/**
 * The services whose registration no longer matches what a live runtime was
 * created with. Computed, never stored; a dead runtime has none.
 */
export function staleServices(runtime: RuntimeRecord, services: Record<string, ServiceRecord>): string[] {
  if (runtime.state === 'dead') return []
  const names = new Set<string>()
  for (const [name, bound] of Object.entries(runtime.services)) {
    const current = serviceOf(services, name)
    if (current === undefined || current.registrationId !== bound.registrationId) names.add(name)
    else if (current.scan !== null && current.scan.digest !== null && current.scan.digest !== bound.digest) names.add(name)
  }
  for (const [name, current] of Object.entries(services)) {
    if (current.scan?.ok === true && !Object.hasOwn(runtime.services, name)) names.add(name)
  }
  return [...names].sort()
}

const PYTHON_KEYWORDS = new Set([
  'and', 'as', 'assert', 'async', 'await', 'break', 'class', 'continue', 'def', 'del', 'elif', 'else', 'except',
  'finally', 'for', 'from', 'global', 'if', 'import', 'in', 'is', 'lambda', 'nonlocal', 'not', 'or', 'pass',
  'raise', 'return', 'try', 'while', 'with', 'yield',
])

/** Why a service cannot be registered under this name, or null (service-use R1, the name part). */
export function serviceNameProblem(name: string): string | null {
  if (!/^[a-z][A-Za-z0-9_]*$/.test(name)) return 'the name must be an identifier that starts with a lowercase letter'
  if (PYTHON_KEYWORDS.has(name)) return `"${name}" is a Python keyword`
  if (name === 'help') return '"help" is taken by svc.help'
  return null
}

/** Why a service cannot be registered under this name and address, or null. */
export function serviceProblem(name: string, url: string): string | null {
  const nameProblem = serviceNameProblem(name)
  if (nameProblem !== null) return nameProblem
  let protocol: string
  try {
    protocol = new URL(url).protocol
  } catch {
    return 'the address is not a URL'
  }
  if (protocol !== 'http:' && protocol !== 'https:') return 'the address must be an http:// or https:// URL'
  return null
}

/** The header the relay adds with the caller's session id (service-relay R10). */
export const SESSION_HEADER = 'X-Watt-Session-Id'
/** Headers the client or the relay sets itself; a registration cannot supply them (compared lowercased). */
const CLIENT_HEADERS = new Set(['host', 'content-type', 'content-length', 'accept', 'connection', 'transfer-encoding', SESSION_HEADER.toLowerCase()])
const HEADER_TOKEN_RE = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/
/** RFC 9110 field-value: visible ASCII, space and tab, no leading or trailing whitespace. */
const HEADER_VALUE_RE = /^[\x21-\x7E](?:[\t\x20-\x7E]*[\x21-\x7E])?$/

/** Whether a value can be sent as an HTTP header value (RFC 9110 field-value, no surrounding whitespace). */
export function isHeaderValue(value: string): boolean {
  return HEADER_VALUE_RE.test(value)
}

/** Why each header row cannot be registered, or null for a good row; the reason never contains the value. */
export function headerProblems(headers: ReadonlyArray<{ name: string, value: string }>): Array<string | null> {
  const seen = new Set<string>()
  return headers.map(({ name, value }) => {
    const lower = name.toLowerCase()
    let problem: string | null = null
    if (!HEADER_TOKEN_RE.test(name)) problem = 'the header name must be an HTTP token (letters, digits and !#$%&\'*+-.^_`|~, no spaces)'
    else if (lower === SESSION_HEADER.toLowerCase()) problem = `"${name}" is set by the relay to the caller's session id and cannot be registered`
    else if (CLIENT_HEADERS.has(lower) || lower.startsWith('mcp-')) problem = `"${name}" is set by the client and cannot be registered`
    else if (seen.has(lower)) problem = `"${name}" is already in this list (header names ignore case)`
    else if (value === '') problem = 'the value must not be empty'
    else if (!isHeaderValue(value)) problem = 'the value may contain only visible ASCII, spaces and tabs, and must not start or end with whitespace'
    seen.add(lower)
    return problem
  })
}

/** The credential record that holds one registration's header values: `<scope>/<id>` in dsh-credentials' grammar. */
export function credentialKeyOf(registrationId: RegistrationId): string {
  return `watt-code/${registrationId.replace('_', '-')}`
}

/** Some runtime's job list or running cell changed; the client reads the list again, it is not a state snapshot. */
export interface JobsChanged {
  v: 1
}

/**
 * The session's selection changed to `current` (null: unbound). The value is
 * carried, so a watcher sees each real change - A to empty, then empty to B -
 * in order instead of reading only the latest state.
 */
export interface SelectionChanged {
  v: 1
  sessionId: string
  current: RuntimeId | null
}

/** The set of runtimes changed (created, stopped, went dead): a client re-reads the list. */
export interface RuntimesChanged {
  v: 1
}

/** One item of a cell's output list, in call order: a show_to_llm line or an image_to_llm path (absolute). */
export type OutputItem = { text: string } | { image: string }

export type CellOutcome =
  | { kind: 'ok' }
  | { kind: 'interrupted' }
  | { kind: 'busy' }
  | { kind: 'no_selection' }
  | { kind: 'model_error'; traceback: string }
  | { kind: 'internal_error'; runtimeId: RuntimeId; executionId: ExecutionId }
  | { kind: 'runtime_unavailable' }
  /** Host-only: the code was sent, then the reply was lost and the runtime is not provably dead. */
  | { kind: 'result_unknown'; runtimeId: RuntimeId; executionId: ExecutionId }
  | { kind: 'dead_not_executed' }
  | { kind: 'dead_during_execution' }
  /** The session's mode no longer matches the runtime's (runtime-permissions R6); the code was not executed. */
  | { kind: 'permission_changed'; sandbox: RuntimeSandbox }

export type CellResult = {
  outputs: OutputItem[]
  outcome: CellOutcome
  /** Present only when the cell tried an output that does not reach the model. */
  unshown?: true
}

export interface RuntimeSummary {
  id: RuntimeId
  cwd: string
  sessionId: string | null
  state: RuntimeState
  availability: Availability | null
  activeExecutionId: ExecutionId | null
  /** Running background jobs (from status); empty when unreachable or dead. */
  jobs: JobSummary[]
  /** Absolute path of the runtime's commands.log. */
  commandsLogPath: string
  /** Services that changed since this runtime was created; empty when up to date or dead. */
  staleServices: string[]
  sandbox: RuntimeSandbox
  /** The bound session's current mode when it differs from `sandbox` (R3); null otherwise, and for new or dead runtimes. */
  permissionChanged: SessionSandboxMode | null
}

/** The conversations that belong together: one Git repository, else one DSH workspace. */
export type SessionGroup =
  | { readonly kind: 'git', readonly commonDir: string }
  | { readonly kind: 'workspace', readonly workspaceId: string }

/** One session the recovery list offers, with the group it belongs to and its current runtime. */
export interface SessionEntry {
  readonly sessionId: string
  /** The session's title (DSH's `title` projection): the name a person reads and renames. */
  readonly title: string | null
  readonly cwd: string | null
  readonly group: SessionGroup
  /** The group's name as a person reads it: the workspace's title, else the directory's name. */
  readonly groupTitle: string
  /** Message time of the session's latest user message, epoch ms. */
  readonly lastActivityAt: number
  readonly running: boolean
  /** The session's current runtime, null when unbound. */
  readonly current: RuntimeId | null
  /** Whether the panel checks this row when it opens (current group, unbound, recent). */
  readonly preselected: boolean
}

export type LogKind = 'stdout' | 'stderr' | 'lifecycle' | 'internal_error'

export interface LogRecord {
  v: 1
  time: string
  runtimeId: RuntimeId
  executionId: ExecutionId | null
  kind: LogKind
  text: string
}

export type LogQuery =
  | { runtimeId: RuntimeId, source: 'runtime' | 'launcher', executionId: ExecutionId | null, cursor: string | null }
  | { ref: string, cursor: string | null }

export interface LogPage {
  records: LogRecord[]
  nextCursor: string | null
}

/** One past or running command job (sh_bg) from the runtime's jobs.jsonl index; its lines have no kind. */
export interface CommandJobRecord {
  id: JobId
  args: string
  purpose: string
  cwd: string
  executionId: string | null
  startedAt: string
  /** null while running, or when the runtime died before the job ended. */
  endedAt: string | null
  ending: typeof COMMAND_JOB_ENDINGS[number] | null
  returncode: number | null
}

/** One past or running background call (svc_bg); args is the coroutine's name. */
export interface CallJobRecord {
  kind: 'call'
  id: JobId
  args: string
  purpose: string
  executionId: string | null
  startedAt: string
  endedAt: string | null
  ending: typeof CALL_JOB_ENDINGS[number] | null
}

export type JobRecord = CommandJobRecord | CallJobRecord

export const COMMAND_JOB_ENDINGS = ['exit', 'killed', 'stopped', 'timeout'] as const
export const CALL_JOB_ENDINGS = ['returned', 'raised', 'cancelled', 'stopped', 'timeout'] as const

export interface JobHistoryPage {
  jobs: JobRecord[]
  nextCursor: string | null
}

/** One job's lines from commands.log. */
export interface JobLogPage {
  lines: string[]
  nextCursor: string | null
}

/**
 * The two output limits, one global setting stored by the host. A one-way
 * door: versioned, and unknown versions or values are refused.
 */
export interface OutputLimits { v: 1, showMaxBytes: number, resultMaxBytes: number }
export const OUTPUT_LIMIT_CHOICES = [2048, 8192, 32768, 131072, 262144, 524288] as const
export const DEFAULT_OUTPUT_LIMITS: OutputLimits = { v: 1, showMaxBytes: 131072, resultMaxBytes: 262144 }

export type ManagementRequest =
  | { v: 2, method: 'list' }
  | { v: 2, method: 'sessions.list', sessionId: string }
  | { v: 2, method: 'create', sessionId: string }
  | {
    v: 2
    method: 'select'
    sessionId: string
    runtimeId: RuntimeId
    expectedCurrent: RuntimeId | null
    discardConfirmed: boolean
  }
  | { v: 2, method: 'stop', runtimeId: RuntimeId }
  | { v: 2, method: 'logs', query: LogQuery }
  | { v: 2, method: 'stopJob', runtimeId: RuntimeId, jobId: JobId }
  | { v: 2, method: 'jobHistory', runtimeId: RuntimeId, cursor: string | null }
  | { v: 2, method: 'jobLog', runtimeId: RuntimeId, jobId: JobId, cursor: string | null }
  | { v: 2, method: 'getLimits' }
  | { v: 2, method: 'setLimits', limits: OutputLimits }
  | { v: 2, method: 'getSwapSettings', sessionId: string | null }
  | { v: 2, method: 'setSwapSettings', settings: SwapSettings }
  | { v: 2, method: 'listServices' }
  | { v: 2, method: 'addService', name: string, url: string, headers: Array<{ name: string, value: string }>, defaultOn: boolean }
  | { v: 2, method: 'addHostService', name: string, defaultOn: boolean }
  | { v: 2, method: 'sessionServices.get', sessionId: string }
  | { v: 2, method: 'sessionServices.set', sessionId: string, registrationId: RegistrationId, on: boolean }
  | { v: 2, method: 'removeService', name: string }
  | { v: 2, method: 'scanServices' }
  | { v: 2, method: 'slots.get', sessionId: string }
  | { v: 2, method: 'slots.apply', sessionId: string, slots: SlotInput[] }
  | { v: 2, method: 'slots.check', sessionId: string }
  | { v: 2, method: 'serviceSections.get', sessionId: string }
  | { v: 2, method: 'serviceSections.set', sessionId: string, registrationId: RegistrationId, sectionId: string, order: number, include: boolean }
  | { v: 2, method: 'serviceSections.update', sessionId: string, registrationId: RegistrationId }
  | { v: 2, method: 'setSectionDefault', name: string, sectionId: string, order: number | null, include: boolean }

/** The swap settings as stored, the session's model window when known, and why a stored record was refused. */
export interface SwapSettingsReply {
  settings: SwapSettings
  contextWindow: number | null
  error: string | null
}

export type ManagementErrorCode =
  | 'BUSY' | 'UNREACHABLE' | 'BOUND' | 'NOT_NEW' | 'SELECTION_CHANGED'
  | 'CONFIRM_REQUIRED' | 'NO_SELECTION' | 'CWD_MISMATCH' | 'BAD_REQUEST' | 'LOG_UNAVAILABLE'

export type ManagementReply =
  | { v: 2, ok: true, value: RuntimeSummary[] | RuntimeSummary | SessionEntry[] | ServicesReply | SessionServicesReply | LogPage | JobHistoryPage | JobLogPage | OutputLimits | SwapSettingsReply | SlotsReply | ServiceSectionsReply | null }
  | { v: 2, ok: false, code: ManagementErrorCode, message: string }

/** Control frames (runtime <-> host). */
export interface Envelope {
  v: 7
  requestId: string
  runtimeId: RuntimeId
}

export type Request = Envelope & (
  | { type: 'hello' }
  | { type: 'status' }
  /** sessionId: the runtime's SESSION_ID, set by the first execute (service-relay R7). */
  | { type: 'execute', executionId: ExecutionId, code: string, showMaxBytes: number, sessionId: string, services: string[] }
  | { type: 'interrupt', executionId: ExecutionId }
  | { type: 'stop' }
  | { type: 'kill_job', jobId: JobId }
  | { type: 'ack_job_notices', jobIds: JobId[] }
)

export type JobEndCause = 'finished' | 'stopped' | 'timeout'

/** A running background job as the runtime reports it: a command (sh_bg) or a call (svc_bg). */
export type JobSummary =
  | { id: JobId, kind: 'command', args: string, purpose: string, startedAt: string, stdoutPath: string, stderrPath: string }
  /** args is the coroutine's name; cancelling: the model cancelled it and its task has not ended yet. */
  | { id: JobId, kind: 'call', args: string, purpose: string, startedAt: string, cancelling: boolean }

/** A job that ended and whose notice the host has not acknowledged yet. */
export interface JobEnded {
  jobId: JobId
  cause: JobEndCause
}

/** A request-less frame: a job ended (sent to every handshaken connection). */
export interface JobEndedEvent {
  v: 7
  requestId: null
  runtimeId: RuntimeId
  type: 'job_ended'
  jobId: JobId
  cause: JobEndCause
}

/** A request-less frame: a failed call found the service's contract changed. Not re-sent when lost. */
export interface ServiceStaleEvent {
  v: 7
  requestId: null
  runtimeId: RuntimeId
  type: 'service_stale'
  service: string
}

export type Response = Envelope & (
  | { type: 'status', state: 'idle' | 'busy', executionId: ExecutionId | null, processGroupId: number, jobs: JobSummary[], ended: JobEnded[] }
  | { type: 'result', executionId: ExecutionId, result: CellResult }
  | { type: 'ok' }
  | { type: 'error', code: 'BUSY' | 'BAD_FRAME' | 'IDENTITY_MISMATCH' | 'VERSION_UNSUPPORTED' | 'NOT_ACTIVE' | 'UNKNOWN_JOB', message: string }
)

/** One runtime's control handshake facts. */
export interface StatusReply {
  state: 'idle' | 'busy'
  executionId: ExecutionId | null
  processGroupId: number
  jobs: JobSummary[]
  ended: JobEnded[]
}

export class ProtocolError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'ProtocolError'
  }
}

export const RUNTIME_PROTOCOL_VERSION = 7
export const CONTROL_TIMEOUT_MS = 2000
export const RUNTIME_LOG_LIMIT_BYTES = 10 * 1024 * 1024
export const LOG_RECORD_CHUNK_BYTES = 8 * 1024
export const LOG_PAGE_LIMIT_BYTES = 64 * 1024
export const LAUNCHER_LOG_LIMIT_BYTES = 1024 * 1024
export const NOTICE_LIMIT_BYTES = 1024
export const STEER_LIMIT_BYTES = 256
export const FINAL_CONTENT_LIMIT_BYTES = 2048
export const NOTICE_SOURCE_KIND = 'watt-code-runtime-notice-v2'
export const NOTICE_HEADER = 'WATT_CODE_RUNTIME_NOTICE_V2'

const RUNTIME_ID_RE = /^rt1_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/
const EXECUTION_ID_RE = /^ex1_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/
const JOB_ID_RE = /^jb1_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/
const NOTICE_ID_RE = /^rn1_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/
const PROCESS_START_SEC_RE = /^\d+$/

/** Runtime id from a fresh UUIDv4; ids are never reused. */
export function newRuntimeId(uuid: string): RuntimeId {
  return `rt1_${uuid.toLowerCase()}`
}

export function newExecutionId(uuid: string): ExecutionId {
  return `ex1_${uuid.toLowerCase()}`
}

export function newNoticeId(uuid: string): NoticeId {
  return `rn1_${uuid.toLowerCase()}`
}

export function isRuntimeId(value: unknown): value is RuntimeId {
  return typeof value === 'string' && RUNTIME_ID_RE.test(value)
}

export function isExecutionId(value: unknown): value is ExecutionId {
  return typeof value === 'string' && EXECUTION_ID_RE.test(value)
}

export function isJobId(value: unknown): value is JobId {
  return typeof value === 'string' && JOB_ID_RE.test(value)
}

export function isNoticeId(value: unknown): value is NoticeId {
  return typeof value === 'string' && NOTICE_ID_RE.test(value)
}

export function isRuntimeState(value: unknown): value is RuntimeState {
  return value === 'new' || value === 'in-use' || value === 'dead'
}

export function isAvailability(value: unknown): value is Availability {
  return value === 'idle' || value === 'busy' || value === 'unreachable'
}

/** Display prefix of one runtime: the first eight hex characters of its UUID. */
export function runtimeShortId(id: RuntimeId): string {
  return id.slice('rt1_'.length, 'rt1_'.length + 8)
}

/** `12345678/ex1_...` — the only ref shape the model or the panel may carry. */
export function formatRef(runtimeId: RuntimeId, executionId: ExecutionId): string {
  return `${runtimeShortId(runtimeId)}/${executionId}`
}

export interface ParsedRef {
  shortId: string
  executionId: ExecutionId
}

export function parseRef(value: unknown): ParsedRef {
  if (typeof value !== 'string') throw new ProtocolError('ref must be a string')
  const match = /^([0-9a-f]{8})\/(ex1_[0-9a-f-]+)$/.exec(value)
  if (match === null || !isExecutionId(match[2]) || match[1] === undefined) throw new ProtocolError('ref is not a runtime short id followed by an execution id')
  return { shortId: match[1], executionId: match[2] }
}

function fail(message: string): never {
  throw new ProtocolError(message)
}

function objectOf(value: unknown, label: string): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) fail(`${label} must be an object`)
  return value as Record<string, unknown>
}

function exactKeys(value: Record<string, unknown>, keys: readonly string[], label: string): void {
  const allowed = new Set(keys)
  for (const key of Object.keys(value)) {
    if (!allowed.has(key)) fail(`${label} has unknown field "${key}"`)
  }
  for (const key of keys) {
    if (!Object.hasOwn(value, key)) fail(`${label} is missing field "${key}"`)
  }
}

function arrayOf(value: unknown, label: string): unknown[] {
  if (!Array.isArray(value)) fail(`${label} must be an array`)
  return value
}

function timestampOf(value: unknown, label: string): string {
  if (typeof value !== 'string' || Number.isNaN(Date.parse(value))) fail(`${label} is not a timestamp`)
  return value
}

function sessionIdOf(value: unknown, label: string): string {
  if (typeof value !== 'string' || value === '') fail(`${label} is malformed`)
  return value
}

function nullableRuntimeId(value: unknown, label: string): RuntimeId | null {
  if (value === null) return null
  if (!isRuntimeId(value)) fail(`${label} is malformed`)
  return value
}

export function parseProcessIdentity(value: unknown): ProcessIdentity {
  const record = objectOf(value, 'process identity')
  exactKeys(record, ['pid', 'uid', 'startSec', 'startUsec'], 'process identity')
  if (typeof record.pid !== 'number' || !Number.isInteger(record.pid) || record.pid <= 0) fail('process identity pid is malformed')
  if (typeof record.uid !== 'number' || !Number.isInteger(record.uid) || record.uid < 0) fail('process identity uid is malformed')
  if (typeof record.startSec !== 'string' || !PROCESS_START_SEC_RE.test(record.startSec)) fail('process identity startSec must be a decimal string')
  if (typeof record.startUsec !== 'number' || !Number.isInteger(record.startUsec) || record.startUsec < 0 || record.startUsec > 999999) {
    fail('process identity startUsec is malformed')
  }
  return { pid: record.pid, uid: record.uid, startSec: record.startSec, startUsec: record.startUsec }
}

export function parseNotice(value: unknown): Notice {
  const record = objectOf(value, 'notice')
  exactKeys(record, ['v', 'id', 'reason', 'previous', 'current', 'variables'], 'notice')
  if (record.v !== 2) fail('notice has an unsupported version')
  if (!isNoticeId(record.id)) fail('notice id is malformed')
  if (record.reason !== 'selected' && record.reason !== 'switched' && record.reason !== 'crashed' && record.reason !== 'stopped') {
    fail('notice reason is unknown')
  }
  if (record.variables !== 'empty' && record.variables !== 'lost' && record.variables !== null) {
    fail('notice variables is unknown')
  }
  return {
    v: 2,
    id: record.id,
    reason: record.reason,
    previous: nullableRuntimeId(record.previous, 'notice previous runtime id'),
    current: nullableRuntimeId(record.current, 'notice current runtime id'),
    variables: record.variables,
  }
}

const DIGEST_RE = /^[0-9a-f]{64}$/

/**
 * A v2 record (from a v2 registry) has no services. A v3 record bound services
 * by address, which no v4 registration can match: it is read with none (its
 * runtime speaks an older control protocol and is unreachable anyway).
 */
export function parseRuntimeRecord(value: unknown, version: 2 | 3 | 4 | 5 = 5): RuntimeRecord {
  const record = objectOf(value, 'runtime record')
  const keys = version === 2 ? ['v', 'id', 'cwd', 'createdAt', 'state', 'process'] : ['v', 'id', 'cwd', 'createdAt', 'state', 'process', 'services']
  exactKeys(record, version === 5 ? [...keys, 'sandbox'] : keys, 'runtime record')
  if (record.v !== version) fail('runtime record has an unsupported version')
  if (!isRuntimeId(record.id)) fail('runtime record id is malformed')
  if (typeof record.cwd !== 'string' || !record.cwd.startsWith('/')) fail('runtime record cwd must be absolute')
  if (!isRuntimeState(record.state)) fail('runtime record state is unknown')
  const services: RuntimeRecord['services'] = {}
  if (version === 3) {
    for (const raw of Object.values(objectOf(record.services, 'runtime record services'))) {
      exactKeys(objectOf(raw, 'runtime record service'), ['url', 'digest'], 'runtime record service')
    }
  }
  if (version >= 4) {
    for (const [name, raw] of Object.entries(objectOf(record.services, 'runtime record services'))) {
      const bound = objectOf(raw, 'runtime record service')
      exactKeys(bound, ['registrationId', 'digest'], 'runtime record service')
      if (!isRegistrationId(bound.registrationId)) fail('runtime record service registrationId is malformed')
      if (typeof bound.digest !== 'string' || !DIGEST_RE.test(bound.digest)) fail('runtime record service digest is malformed')
      services[name] = { registrationId: bound.registrationId, digest: bound.digest }
    }
  }
  // Records before v5 were all started under workspace-write (runtime-permissions R2).
  if (version === 5 && !isRuntimeSandbox(record.sandbox)) fail('runtime record sandbox is unknown')
  return {
    v: 5,
    id: record.id,
    cwd: record.cwd,
    createdAt: timestampOf(record.createdAt, 'runtime record createdAt'),
    state: record.state,
    process: record.process === null ? null : parseProcessIdentity(record.process),
    services,
    sandbox: version === 5 ? record.sandbox as RuntimeSandbox : 'workspace-write',
  }
}

export function isRuntimeSandbox(value: unknown): value is RuntimeSandbox {
  return value === 'workspace-write' || value === 'danger-full-access'
}

export function isSessionSandboxMode(value: unknown): value is SessionSandboxMode {
  return value === 'read-only' || isRuntimeSandbox(value)
}

const SECTION_ID_RE = /^[a-z][a-z0-9-]{0,63}$/

/** A section id as service-instructions R1 defines it. */
export function isSectionId(value: unknown): value is string {
  return typeof value === 'string' && SECTION_ID_RE.test(value)
}

const REGISTRATION_ID_RE = /^sr1_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/

export function isRegistrationId(value: unknown): value is RegistrationId {
  return typeof value === 'string' && REGISTRATION_ID_RE.test(value)
}

/** Registration id from a fresh UUIDv4; ids are never reused. */
export function newRegistrationId(uuid: string): RegistrationId {
  return `sr1_${uuid.toLowerCase()}`
}

function nullableString(value: unknown, label: string): string | null {
  if (value !== null && typeof value !== 'string') fail(`${label} must be a string or null`)
  return value
}

function parseServiceScan(value: unknown): ScanState {
  if (value === null) return null
  const scan = objectOf(value, 'service scan')
  const at = timestampOf(scan.at, 'service scan at')
  if (scan.ok === true) {
    exactKeys(scan, ['at', 'ok', 'digest', 'functions', 'title', 'version'], 'service scan')
    if (typeof scan.digest !== 'string' || !DIGEST_RE.test(scan.digest)) fail('service scan digest is malformed')
    if (typeof scan.functions !== 'number' || !Number.isInteger(scan.functions) || scan.functions < 0) fail('service scan functions is malformed')
    return { at, ok: true, digest: scan.digest, functions: scan.functions, title: nullableString(scan.title, 'service scan title'), version: nullableString(scan.version, 'service scan version') }
  }
  if (scan.ok !== false) fail('service scan ok must be a boolean')
  exactKeys(scan, ['at', 'ok', 'error', 'digest'], 'service scan')
  if (typeof scan.error !== 'string') fail('service scan error must be a string')
  if (scan.digest !== null && (typeof scan.digest !== 'string' || !DIGEST_RE.test(scan.digest))) fail('service scan digest is malformed')
  return { at, ok: false, error: scan.error, digest: scan.digest }
}

/** The stored shape only; whether a service's instructions are usable was judged by the scan (instructions.py). */
export function parseInstructions(value: unknown): InstructionsState {
  if (value === null) return null
  const record = objectOf(value, 'service instructions')
  if (Object.hasOwn(record, 'error')) {
    exactKeys(record, ['error'], 'service instructions')
    if (typeof record.error !== 'string') fail('service instructions error must be a string')
    return { error: record.error }
  }
  exactKeys(record, ['sections'], 'service instructions')
  return {
    sections: arrayOf(record.sections, 'service instructions sections').map((raw) => {
      const section = objectOf(raw, 'service instructions section')
      exactKeys(section, ['id', 'title', 'text'], 'service instructions section')
      if (typeof section.id !== 'string' || typeof section.title !== 'string' || typeof section.text !== 'string') fail('service instructions section id, title and text must be strings')
      return { id: section.id, title: section.title, text: section.text }
    }),
  }
}

function headerNamesOf(value: unknown, keys: readonly string[], label: string): Array<Record<string, unknown> & { name: string }> {
  const rows = arrayOf(value, label).map((raw) => {
    const row = objectOf(raw, label)
    exactKeys(row, keys, label)
    if (typeof row.name !== 'string') fail(`${label} name must be a string`)
    return row as Record<string, unknown> & { name: string }
  })
  if (headerProblems(rows.map(row => ({ name: row.name, value: 'x' }))).some(problem => problem !== null)) fail(`${label} is not registrable`)
  return rows
}

/**
 * A v1 record (from a v3 registry) had no headers; it is read as a URL record
 * with none and a fresh registrationId. A v2 record (from a v4 registry) is a
 * URL record. A v3 or newer record names its
 * kind; an unknown kind, or a host record with `url` or `headers`, is refused.
 */
function parseSectionDefaults(value: unknown): Record<string, SectionDefault> {
  const defaults: Record<string, SectionDefault> = {}
  for (const [id, raw] of Object.entries(objectOf(value, 'service record sectionDefaults'))) {
    if (!isSectionId(id)) fail('service record sectionDefaults key is not a section id')
    const entry = objectOf(raw, 'section default')
    exactKeys(entry, ['order', 'include'], 'section default')
    if ((entry.order !== null && !isOrder(entry.order)) || typeof entry.include !== 'boolean') fail('section default is malformed')
    defaults[id] = { order: entry.order, include: entry.include }
  }
  return defaults
}

export function parseServiceRecord(value: unknown, version: 1 | 2 | 3 | 4 | 5 | 6 = 6): ServiceRecord {
  const record = objectOf(value, 'service record')
  if (record.v !== version) fail('service record has an unsupported version')
  const defaultOn = version >= 4 ? record.defaultOn : true
  if (typeof defaultOn !== 'boolean') fail('service record defaultOn must be a boolean')
  const instructions = version >= 5 ? parseInstructions(record.instructions) : null
  const sectionDefaults = version === 6 ? parseSectionDefaults(record.sectionDefaults) : {}
  const defaultKeys = [...(version >= 4 ? ['defaultOn'] : []), ...(version >= 5 ? ['instructions'] : []), ...(version === 6 ? ['sectionDefaults'] : [])]
  if (version >= 3 && record.kind === 'host') {
    exactKeys(record, ['v', 'kind', 'name', 'registrationId', 'addedAt', 'scan', ...defaultKeys], 'host service record')
    if (typeof record.name !== 'string') fail('service record name must be a string')
    const problem = serviceNameProblem(record.name)
    if (problem !== null) fail(`service record is not registrable: ${problem}`)
    if (!isRegistrationId(record.registrationId)) fail('service record registrationId is malformed')
    return { v: 6, defaultOn, kind: 'host', name: record.name, registrationId: record.registrationId, addedAt: timestampOf(record.addedAt, 'service record addedAt'), scan: parseServiceScan(record.scan), instructions, sectionDefaults }
  }
  if (version >= 3 && record.kind !== 'url') fail('service record kind is unknown')
  const keys = ['v', 'name', 'url', 'addedAt', 'scan', ...(version === 1 ? [] : ['registrationId', 'headers']), ...(version >= 3 ? ['kind'] : []), ...defaultKeys]
  exactKeys(record, keys, 'service record')
  if (typeof record.name !== 'string' || typeof record.url !== 'string') fail('service record name and url must be strings')
  const problem = serviceProblem(record.name, record.url)
  if (problem !== null) fail(`service record is not registrable: ${problem}`)
  if (version !== 1 && !isRegistrationId(record.registrationId)) fail('service record registrationId is malformed')
  return {
    v: 6,
    defaultOn,
    kind: 'url',
    name: record.name,
    registrationId: version !== 1 ? record.registrationId as RegistrationId : newRegistrationId(globalThis.crypto.randomUUID()),
    url: record.url,
    headers: version !== 1 ? headerNamesOf(record.headers, ['name'], 'service record header').map(row => ({ name: row.name })) : [],
    addedAt: timestampOf(record.addedAt, 'service record addedAt'),
    scan: parseServiceScan(record.scan),
    instructions,
    sectionDefaults,
  }
}

export function parseServiceListing(value: unknown): ServiceListing {
  const record = objectOf(value, 'service listing')
  if (record.kind === 'host') {
    const service = parseServiceRecord(record)
    if (service.kind !== 'host') fail('service listing kind is unknown')
    return service
  }
  exactKeys(record, ['v', 'kind', 'name', 'registrationId', 'url', 'headers', 'addedAt', 'scan', 'defaultOn', 'instructions', 'sectionDefaults'], 'service listing')
  const headers = headerNamesOf(record.headers, ['name', 'set'], 'service listing header').map((row) => {
    if (typeof row.set !== 'boolean') fail('service listing header set must be a boolean')
    return { name: row.name, set: row.set }
  })
  const service = parseServiceRecord({ ...record, headers: headers.map(row => ({ name: row.name })) })
  if (service.kind !== 'url') fail('service listing kind is unknown')
  return { ...service, headers }
}

export function parseBinding(value: unknown, runtimeIds: ReadonlySet<string>): Binding {
  const record = objectOf(value, 'binding')
  exactKeys(record, ['v', 'sessionId', 'runtimeId', 'pending'], 'binding')
  if (record.v !== 2) fail('binding has an unsupported version')
  const runtimeId = nullableRuntimeId(record.runtimeId, 'binding runtime id')
  if (runtimeId !== null && !runtimeIds.has(runtimeId)) fail('binding points at an unregistered runtime')
  const pending = arrayOf(record.pending, 'binding pending').map(parseNotice)
  return { v: 2, sessionId: sessionIdOf(record.sessionId, 'binding sessionId'), runtimeId, pending }
}

/** Registry version -> the runtime and service record versions it holds (host-services sketch). */
const RECORD_VERSIONS = {
  2: { runtime: 2, service: null },
  3: { runtime: 3, service: 1 },
  4: { runtime: 4, service: 2 },
  5: { runtime: 4, service: 3 },
  6: { runtime: 5, service: 3 },
  7: { runtime: 5, service: 4 },
  8: { runtime: 5, service: 5 },
  9: { runtime: 5, service: 6 },
} as const

/**
 * Strict registry parse; a malformed record rejects the whole open. Older
 * bodies are read as v9 (v8 and older: no section has defaults; v7 and older: no service has instructions; v6 and older: services default on, no session overrides; v5 and older: every runtime gets sandbox
 * 'workspace-write'; v4: services become `kind: 'url'`; v3: services gain
 * registrationIds and no headers, runtimes lose their address bindings; v2: no
 * services) and stored as v9 by the next write; any other version is refused.
 */
export function parseRegistry(value: unknown): Registry {
  const record = objectOf(value, 'registry')
  if (record.v !== 2 && record.v !== 3 && record.v !== 4 && record.v !== 5 && record.v !== 6 && record.v !== 7 && record.v !== 8 && record.v !== 9) fail('registry has an unsupported version')
  const versions = RECORD_VERSIONS[record.v]
  exactKeys(record, versions.service === null ? ['v', 'runtimes', 'bindings'] : ['v', 'runtimes', 'bindings', 'services', ...(record.v >= 7 ? ['sessionServices'] : [])], 'registry')
  const runtimeEntries = objectOf(record.runtimes, 'registry runtimes')
  const runtimes: Record<string, RuntimeRecord> = {}
  for (const [key, raw] of Object.entries(runtimeEntries)) {
    const runtime = parseRuntimeRecord(raw, versions.runtime)
    if (runtime.id !== key) fail(`runtime record key "${key}" does not match its id`)
    runtimes[key] = runtime
  }
  const bindingEntries = objectOf(record.bindings, 'registry bindings')
  const bindings: Record<string, Binding> = {}
  const boundRuntimes = new Set<string>()
  for (const [key, raw] of Object.entries(bindingEntries)) {
    const binding = parseBinding(raw, new Set(Object.keys(runtimes)))
    if (binding.sessionId !== key) fail(`binding key "${key}" does not match its sessionId`)
    if (binding.runtimeId !== null) {
      if (boundRuntimes.has(binding.runtimeId)) fail(`runtime "${binding.runtimeId}" is bound to more than one session`)
      boundRuntimes.add(binding.runtimeId)
    }
    bindings[key] = binding
  }
  const services: Record<string, ServiceRecord> = {}
  if (versions.service !== null) {
    for (const [key, raw] of Object.entries(objectOf(record.services, 'registry services'))) {
      const service = parseServiceRecord(raw, versions.service)
      if (service.name !== key) fail(`service record key "${key}" does not match its name`)
      services[key] = service
    }
  }
  const sessionServices: Registry['sessionServices'] = Object.create(null)
  if (record.v >= 7) {
    for (const [key, raw] of Object.entries(objectOf(record.sessionServices, 'registry sessionServices'))) {
      const session = sessionIdOf(key, 'sessionServices sessionId')
      const chosen: Record<RegistrationId, boolean> = {}
      for (const [id, on] of Object.entries(objectOf(raw, 'session service overrides'))) {
        if (!isRegistrationId(id) || typeof on !== 'boolean') fail('invalid session service override')
        chosen[id] = on
      }
      sessionServices[session] = chosen
    }
  }
  return { v: 9, runtimes, bindings, services, sessionServices }
}

export function emptyRegistry(): Registry {
  return { v: 9, runtimes: {}, bindings: {}, services: {}, sessionServices: Object.create(null) }
}

/** Structural `parse` for storage-domain's schema slot (it only calls parse). */
export function schemaOf<T>(parse: (value: unknown) => T): { parse: (value: unknown) => T } {
  return { parse }
}

export function parseOutputItem(value: unknown): OutputItem {
  const record = objectOf(value, 'output item')
  if ('image' in record) {
    exactKeys(record, ['image'], 'output item')
    if (typeof record.image !== 'string' || !record.image.startsWith('/')) fail('output item image must be an absolute path')
    return { image: record.image }
  }
  exactKeys(record, ['text'], 'output item')
  if (typeof record.text !== 'string') fail('output item text must be a string')
  return { text: record.text }
}

export function parseCellResult(value: unknown): CellResult {
  const record = objectOf(value, 'cell result')
  const flagged = 'unshown' in record
  if (flagged && record.unshown !== true) fail('cell result unshown must be true when present')
  exactKeys(record, flagged ? ['outputs', 'outcome', 'unshown'] : ['outputs', 'outcome'], 'cell result')
  const unshown: { unshown?: true } = flagged ? { unshown: true } : {}
  const outputs = arrayOf(record.outputs, 'cell result outputs').map(parseOutputItem)
  const outcome = objectOf(record.outcome, 'cell result outcome')
  const kind = outcome.kind
  switch (kind) {
    case 'ok':
    case 'interrupted':
    case 'busy':
    case 'no_selection':
    case 'runtime_unavailable':
    case 'dead_not_executed':
    case 'dead_during_execution':
      exactKeys(outcome, ['kind'], 'cell outcome')
      return { ...unshown, outputs, outcome: { kind } }
    case 'permission_changed':
      exactKeys(outcome, ['kind', 'sandbox'], 'cell outcome')
      if (!isRuntimeSandbox(outcome.sandbox)) fail('cell outcome sandbox is unknown')
      return { ...unshown, outputs, outcome: { kind, sandbox: outcome.sandbox } }
    case 'model_error':
      exactKeys(outcome, ['kind', 'traceback'], 'cell outcome')
      if (typeof outcome.traceback !== 'string') fail('model_error traceback must be a string')
      return { ...unshown, outputs, outcome: { kind, traceback: outcome.traceback } }
    case 'internal_error':
    case 'result_unknown':
      exactKeys(outcome, ['kind', 'runtimeId', 'executionId'], 'cell outcome')
      if (!isRuntimeId(outcome.runtimeId)) fail(`${kind} runtime id is malformed`)
      if (!isExecutionId(outcome.executionId)) fail(`${kind} execution id is malformed`)
      return { ...unshown, outputs, outcome: { kind, runtimeId: outcome.runtimeId, executionId: outcome.executionId } }
    default:
      fail('cell outcome kind is unknown')
  }
}

export function parseRuntimeSummary(value: unknown): RuntimeSummary {
  const record = objectOf(value, 'runtime summary')
  exactKeys(record, ['id', 'cwd', 'sessionId', 'state', 'availability', 'activeExecutionId', 'jobs', 'commandsLogPath', 'staleServices', 'sandbox', 'permissionChanged'], 'runtime summary')
  if (!isRuntimeSandbox(record.sandbox)) fail('runtime summary sandbox is unknown')
  if (record.permissionChanged !== null && !isSessionSandboxMode(record.permissionChanged)) fail('runtime summary permissionChanged is unknown')
  const stale = arrayOf(record.staleServices, 'runtime summary staleServices')
  if (!stale.every(name => typeof name === 'string')) fail('runtime summary staleServices must be strings')
  if (typeof record.commandsLogPath !== 'string' || !record.commandsLogPath.startsWith('/')) fail('runtime summary commandsLogPath must be absolute')
  if (!isRuntimeId(record.id)) fail('runtime summary id is malformed')
  if (typeof record.cwd !== 'string' || !record.cwd.startsWith('/')) fail('runtime summary cwd must be absolute')
  if (!isRuntimeState(record.state)) fail('runtime summary state is unknown')
  if (record.availability !== null && !isAvailability(record.availability)) fail('runtime summary availability is unknown')
  let activeExecutionId: ExecutionId | null = null
  if (record.activeExecutionId !== null) {
    if (!isExecutionId(record.activeExecutionId)) fail('runtime summary active execution id is malformed')
    activeExecutionId = record.activeExecutionId
  }
  return {
    id: record.id,
    cwd: record.cwd,
    sessionId: record.sessionId === null ? null : sessionIdOf(record.sessionId, 'runtime summary sessionId'),
    state: record.state,
    availability: record.availability,
    activeExecutionId,
    jobs: arrayOf(record.jobs, 'runtime summary jobs').map(parseJobSummary),
    commandsLogPath: record.commandsLogPath,
    staleServices: stale,
    sandbox: record.sandbox,
    permissionChanged: record.permissionChanged,
  }
}

export function parseJobsChanged(value: unknown): JobsChanged {
  const record = objectOf(value, 'jobs change')
  exactKeys(record, ['v'], 'jobs change')
  if (record.v !== 1) fail('jobs change has an unsupported version')
  return { v: 1 }
}

export function parseSelectionChanged(value: unknown): SelectionChanged {
  const record = objectOf(value, 'selection change')
  exactKeys(record, ['v', 'sessionId', 'current'], 'selection change')
  if (record.v !== 1) fail('selection change has an unsupported version')
  return {
    v: 1,
    sessionId: sessionIdOf(record.sessionId, 'selection change sessionId'),
    current: nullableRuntimeId(record.current, 'selection change current'),
  }
}

export function parseRuntimesChanged(value: unknown): RuntimesChanged {
  const record = objectOf(value, 'runtimes change')
  exactKeys(record, ['v'], 'runtimes change')
  if (record.v !== 1) fail('runtimes change has an unsupported version')
  return { v: 1 }
}

function parseJobCause(value: unknown, label: string): JobEndCause {
  if (value !== 'finished' && value !== 'stopped' && value !== 'timeout') fail(`${label} cause is unknown`)
  return value
}

export function parseJobSummary(value: unknown): JobSummary {
  const record = objectOf(value, 'job')
  if (record.kind !== 'command' && record.kind !== 'call') fail('job kind is unknown')
  const own = record.kind === 'command' ? ['stdoutPath', 'stderrPath'] : ['cancelling']
  exactKeys(record, ['id', 'kind', 'args', 'purpose', 'startedAt', ...own], 'job')
  if (!isJobId(record.id)) fail('job id is malformed')
  for (const key of ['args', 'purpose', 'startedAt'] as const) {
    if (typeof record[key] !== 'string') fail(`job ${key} must be a string`)
  }
  const shared = { id: record.id, args: record.args as string, purpose: record.purpose as string, startedAt: record.startedAt as string }
  if (record.kind === 'call') {
    if (typeof record.cancelling !== 'boolean') fail('job cancelling must be a boolean')
    return { ...shared, kind: 'call', cancelling: record.cancelling }
  }
  if (typeof record.stdoutPath !== 'string' || typeof record.stderrPath !== 'string') fail('job output paths must be strings')
  return { ...shared, kind: 'command', stdoutPath: record.stdoutPath, stderrPath: record.stderrPath }
}

function parseJobEnded(value: unknown): JobEnded {
  const record = objectOf(value, 'ended job')
  exactKeys(record, ['jobId', 'cause'], 'ended job')
  if (!isJobId(record.jobId)) fail('ended job id is malformed')
  return { jobId: record.jobId, cause: parseJobCause(record.cause, 'ended job') }
}

/** Validate a request-less frame: job_ended or service_stale. */
export function parseEventFrame(value: unknown, runtimeId: RuntimeId): JobEndedEvent | ServiceStaleEvent {
  const record = objectOf(value, 'event frame')
  if (record.v !== RUNTIME_PROTOCOL_VERSION) fail('event frame has an unsupported version')
  if (record.requestId !== null) fail('event frame must have a null requestId')
  if (record.runtimeId !== runtimeId) fail('event frame runtimeId does not match')
  if (record.type === 'service_stale') {
    exactKeys(record, ['v', 'requestId', 'runtimeId', 'type', 'service'], 'event frame')
    if (typeof record.service !== 'string') fail('event frame service must be a string')
    return { v: 7, requestId: null, runtimeId, type: 'service_stale', service: record.service }
  }
  exactKeys(record, ['v', 'requestId', 'runtimeId', 'type', 'jobId', 'cause'], 'event frame')
  if (record.type !== 'job_ended') fail('event frame type is unknown')
  if (!isJobId(record.jobId)) fail('event frame job id is malformed')
  return { v: 7, requestId: null, runtimeId, type: 'job_ended', jobId: record.jobId, cause: parseJobCause(record.cause, 'event frame') }
}

export function parseStatus(value: unknown): StatusReply {
  const record = objectOf(value, 'status')
  exactKeys(record, ['state', 'executionId', 'processGroupId', 'jobs', 'ended'], 'status')
  if (record.state !== 'idle' && record.state !== 'busy') fail('status state is unknown')
  if (record.executionId !== null && !isExecutionId(record.executionId)) fail('status execution id is malformed')
  if (typeof record.processGroupId !== 'number' || !Number.isInteger(record.processGroupId) || record.processGroupId <= 0) {
    fail('status processGroupId is malformed')
  }
  return {
    state: record.state,
    executionId: record.executionId,
    processGroupId: record.processGroupId,
    jobs: arrayOf(record.jobs, 'status jobs').map(parseJobSummary),
    ended: arrayOf(record.ended, 'status ended').map(parseJobEnded),
  }
}

/** Validate one response frame from the runtime for a request. */
export function parseResponseFrame(value: unknown, requestId: string, runtimeId: RuntimeId): Response {
  const record = objectOf(value, 'response frame')
  if (record.v !== RUNTIME_PROTOCOL_VERSION) fail('response frame has an unsupported version')
  if (record.requestId !== requestId) fail('response frame requestId does not match')
  if (record.runtimeId !== runtimeId) fail('response frame runtimeId does not match')
  const type = record.type
  switch (type) {
    case 'status': {
      exactKeys(record, ['v', 'requestId', 'runtimeId', 'type', 'state', 'executionId', 'processGroupId', 'jobs', 'ended'], 'status response')
      const status = parseStatus({
        state: record.state, executionId: record.executionId, processGroupId: record.processGroupId, jobs: record.jobs, ended: record.ended,
      })
      return { v: 7, requestId, runtimeId, type, ...status }
    }
    case 'result': {
      exactKeys(record, ['v', 'requestId', 'runtimeId', 'type', 'executionId', 'result'], 'result response')
      if (!isExecutionId(record.executionId)) fail('result execution id is malformed')
      return { v: 7, requestId, runtimeId, type, executionId: record.executionId, result: parseCellResult(record.result) }
    }
    case 'ok':
      exactKeys(record, ['v', 'requestId', 'runtimeId', 'type'], 'ok response')
      return { v: 7, requestId, runtimeId, type }
    case 'error': {
      exactKeys(record, ['v', 'requestId', 'runtimeId', 'type', 'code', 'message'], 'error response')
      const codes = ['BUSY', 'BAD_FRAME', 'IDENTITY_MISMATCH', 'VERSION_UNSUPPORTED', 'NOT_ACTIVE', 'UNKNOWN_JOB'] as const
      if (!codes.includes(record.code as never)) fail('error code is unknown')
      if (typeof record.message !== 'string') fail('error message must be a string')
      return { v: 7, requestId, runtimeId, type, code: record.code as typeof codes[number], message: record.message }
    }
    default:
      fail('response frame type is unknown')
  }
}

const ERROR_CODES: readonly ManagementErrorCode[] = [
  'BUSY', 'UNREACHABLE', 'BOUND', 'NOT_NEW', 'SELECTION_CHANGED',
  'CONFIRM_REQUIRED', 'NO_SELECTION', 'CWD_MISMATCH', 'BAD_REQUEST', 'LOG_UNAVAILABLE',
]

export function parseLogPage(value: unknown): LogPage {
  const record = objectOf(value, 'log page')
  exactKeys(record, ['records', 'nextCursor'], 'log page')
  const records = arrayOf(record.records, 'log page records').map(parseLogRecord)
  if (record.nextCursor !== null && typeof record.nextCursor !== 'string') fail('log page nextCursor must be a string or null')
  return { records, nextCursor: record.nextCursor }
}

function parseCursor(value: unknown, label: string): string | null {
  if (value !== null && typeof value !== 'string') fail(`${label} must be a string or null`)
  return value
}

function parseJobRecord(value: unknown): JobRecord {
  const record = objectOf(value, 'job record')
  const call = Object.hasOwn(record, 'kind')
  if (call && record.kind !== 'call') fail('job record kind is unknown')
  exactKeys(record, call
    ? ['kind', 'id', 'args', 'purpose', 'executionId', 'startedAt', 'endedAt', 'ending']
    : ['id', 'args', 'purpose', 'cwd', 'executionId', 'startedAt', 'endedAt', 'ending', 'returncode'], 'job record')
  if (!isJobId(record.id)) fail('job record id is malformed')
  for (const key of call ? ['args', 'purpose', 'startedAt'] : ['args', 'purpose', 'cwd', 'startedAt']) {
    if (typeof record[key] !== 'string') fail(`job record ${key} must be a string`)
  }
  for (const key of ['executionId', 'endedAt'] as const) {
    if (record[key] !== null && typeof record[key] !== 'string') fail(`job record ${key} must be a string or null`)
  }
  const endings: readonly unknown[] = call ? CALL_JOB_ENDINGS : COMMAND_JOB_ENDINGS
  if (record.ending !== null && !endings.includes(record.ending)) fail('job record ending is unknown')
  if (!call && record.returncode !== null && typeof record.returncode !== 'number') fail('job record returncode must be a number or null')
  return record as unknown as JobRecord
}

export function parseOutputLimits(value: unknown): OutputLimits {
  const record = objectOf(value, 'output limits')
  if (record.v !== 1) fail('output limits have an unknown version')
  exactKeys(record, ['v', 'showMaxBytes', 'resultMaxBytes'], 'output limits')
  const choices: readonly unknown[] = OUTPUT_LIMIT_CHOICES
  if (!choices.includes(record.showMaxBytes) || !choices.includes(record.resultMaxBytes)) {
    fail('output limits must be among the offered choices')
  }
  const showMaxBytes = record.showMaxBytes as number
  const resultMaxBytes = record.resultMaxBytes as number
  if (resultMaxBytes < showMaxBytes) fail('the result limit must not be smaller than the per-message limit')
  return { v: 1, showMaxBytes, resultMaxBytes }
}

export function parseServicesReply(value: unknown): ServicesReply {
  const reply = objectOf(value, 'services reply')
  exactKeys(reply, ['services', 'offers'], 'services reply')
  const offers = arrayOf(reply.offers, 'services reply offers').map((raw) => {
    const offer = objectOf(raw, 'host service offer')
    exactKeys(offer, ['name', 'description'], 'host service offer')
    if (typeof offer.name !== 'string' || typeof offer.description !== 'string') fail('host service offer name and description must be strings')
    return { name: offer.name, description: offer.description }
  })
  return { services: arrayOf(reply.services, 'services reply services').map(parseServiceListing), offers }
}

export function parseSessionServicesReply(value: unknown): SessionServicesReply {
  const record = objectOf(value, 'session services reply')
  exactKeys(record, ['services'], 'session services reply')
  return { services: arrayOf(record.services, 'session services').map(raw => {
    const row = objectOf(raw, 'session service')
    exactKeys(row, ['name', 'registrationId', 'on'], 'session service')
    if (typeof row.name !== 'string' || !isRegistrationId(row.registrationId) || typeof row.on !== 'boolean') fail('invalid session service')
    return { name: row.name, registrationId: row.registrationId, on: row.on }
  }) }
}

function parseSessionServiceCopy(value: unknown): SessionServiceCopy {
  const copy = objectOf(value, 'service sections copy')
  exactKeys(copy, ['registrationId', 'name', 'sections'], 'service sections copy')
  if (!isRegistrationId(copy.registrationId) || typeof copy.name !== 'string') fail('service sections copy registrationId or name is malformed')
  const ids = new Set<string>()
  const sections = arrayOf(copy.sections, 'service sections copy sections').map((raw) => {
    const section = objectOf(raw, 'session section')
    exactKeys(section, ['id', 'title', 'text', 'order', 'include'], 'session section')
    if (!isSectionId(section.id) || typeof section.title !== 'string' || typeof section.text !== 'string' || !isOrder(section.order) || typeof section.include !== 'boolean') fail('session section is malformed')
    if (ids.has(section.id)) fail('session section id is repeated')
    ids.add(section.id)
    return { id: section.id, title: section.title, text: section.text, order: section.order, include: section.include }
  })
  return { registrationId: copy.registrationId, name: copy.name, sections }
}

function parseCopies(value: unknown): SessionServiceCopy[] {
  const copies = arrayOf(value, 'service sections copies').map(parseSessionServiceCopy)
  if (new Set(copies.map(copy => copy.registrationId)).size !== copies.length) fail('service sections registrationId is repeated')
  return copies
}

/** A v1 service sections record; anything else (another version, a damaged shape) throws. */
export function parseServiceSectionsRecord(value: unknown): ServiceSectionsRecord {
  const record = objectOf(value, 'service sections record')
  exactKeys(record, ['v', 'services'], 'service sections record')
  if (record.v !== 1) fail('service sections record has an unsupported version')
  return { v: 1, services: parseCopies(record.services) }
}

export function parseServiceSectionsReply(value: unknown): ServiceSectionsReply {
  const reply = objectOf(value, 'service sections reply')
  exactKeys(reply, ['copies', 'updatable'], 'service sections reply')
  const updatable = arrayOf(reply.updatable, 'service sections updatable')
  if (!updatable.every(isRegistrationId)) fail('service sections updatable is malformed')
  return { copies: parseCopies(reply.copies), updatable }
}

function parseManagementValue(value: unknown): RuntimeSummary[] | RuntimeSummary | ServicesReply | SessionServicesReply | LogPage | JobHistoryPage | JobLogPage | OutputLimits | SwapSettingsReply | SlotsReply | ServiceSectionsReply | null {
  if (value === null) return null
  if (typeof value === 'object' && Object.hasOwn(value, 'copies')) return parseServiceSectionsReply(value)
  if (typeof value === 'object' && Object.hasOwn(value, 'ok')) return parseSlotsReply(value)
  if (typeof value === 'object' && Object.hasOwn(value, 'settings')) {
    const reply = objectOf(value, 'swap settings reply')
    exactKeys(reply, ['settings', 'contextWindow', 'error'], 'swap settings reply')
    if (reply.contextWindow !== null && typeof reply.contextWindow !== 'number') fail('swap settings contextWindow must be a number or null')
    if (reply.error !== null && typeof reply.error !== 'string') fail('swap settings error must be a string or null')
    return { settings: parseSwapSettings(reply.settings), contextWindow: reply.contextWindow, error: reply.error }
  }
  if (typeof value === 'object' && Object.hasOwn(value, 'showMaxBytes')) return parseOutputLimits(value)
  if (typeof value === 'object' && Object.hasOwn(value, 'services') && Object.hasOwn(value, 'offers')) return parseServicesReply(value)
  if (typeof value === 'object' && Object.hasOwn(value, 'services')) return parseSessionServicesReply(value)
  if (Array.isArray(value)) return value.map(parseRuntimeSummary)
  if (typeof value === 'object' && Object.hasOwn(value, 'records')) return parseLogPage(value)
  if (typeof value === 'object' && Object.hasOwn(value, 'jobs') && Object.hasOwn(value, 'nextCursor')) {
    const page = objectOf(value, 'job history page')
    exactKeys(page, ['jobs', 'nextCursor'], 'job history page')
    return { jobs: arrayOf(page.jobs, 'job history jobs').map(parseJobRecord), nextCursor: parseCursor(page.nextCursor, 'job history nextCursor') }
  }
  if (typeof value === 'object' && Object.hasOwn(value, 'lines')) {
    const page = objectOf(value, 'job log page')
    exactKeys(page, ['lines', 'nextCursor'], 'job log page')
    const lines = arrayOf(page.lines, 'job log lines')
    if (!lines.every(line => typeof line === 'string')) fail('job log lines must be strings')
    return { lines, nextCursor: parseCursor(page.nextCursor, 'job log nextCursor') }
  }
  return parseRuntimeSummary(value)
}

export function parseManagementReply(value: unknown): ManagementReply {
  const record = objectOf(value, 'management reply')
  if (record.v !== 2) fail('management reply has an unsupported version')
  if (record.ok === true) {
    exactKeys(record, ['v', 'ok', 'value'], 'management reply')
    return { v: 2, ok: true, value: parseManagementValue(record.value) }
  }
  if (record.ok === false) {
    exactKeys(record, ['v', 'ok', 'code', 'message'], 'management reply')
    if (!ERROR_CODES.includes(record.code as never)) fail('management reply code is unknown')
    if (typeof record.message !== 'string') fail('management reply message must be a string')
    return { v: 2, ok: false, code: record.code as ManagementErrorCode, message: record.message }
  }
  fail('management reply ok must be a boolean')
}

export function parseManagementRequest(value: unknown): ManagementRequest {
  const record = objectOf(value, 'management request')
  if (record.v !== 2) fail('management request has an unsupported version')
  const method = record.method
  switch (method) {
    case 'list':
      exactKeys(record, ['v', 'method'], 'list request')
      return { v: 2, method }
    case 'sessions.list':
      exactKeys(record, ['v', 'method', 'sessionId'], 'sessions.list request')
      return { v: 2, method, sessionId: sessionIdOf(record.sessionId, 'sessions.list sessionId') }
    case 'create':
      exactKeys(record, ['v', 'method', 'sessionId'], 'create request')
      return { v: 2, method, sessionId: sessionIdOf(record.sessionId, 'create sessionId') }
    case 'select':
      exactKeys(record, ['v', 'method', 'sessionId', 'runtimeId', 'expectedCurrent', 'discardConfirmed'], 'select request')
      if (!isRuntimeId(record.runtimeId)) fail('select runtime id is malformed')
      if (typeof record.discardConfirmed !== 'boolean') fail('select discardConfirmed must be a boolean')
      return {
        v: 2,
        method,
        sessionId: sessionIdOf(record.sessionId, 'select sessionId'),
        runtimeId: record.runtimeId,
        expectedCurrent: nullableRuntimeId(record.expectedCurrent, 'select expectedCurrent'),
        discardConfirmed: record.discardConfirmed,
      }
    case 'stop':
      exactKeys(record, ['v', 'method', 'runtimeId'], 'stop request')
      if (!isRuntimeId(record.runtimeId)) fail('stop runtime id is malformed')
      return { v: 2, method, runtimeId: record.runtimeId }
    case 'logs':
      exactKeys(record, ['v', 'method', 'query'], 'logs request')
      return { v: 2, method, query: parseLogQuery(record.query) }
    case 'stopJob':
      exactKeys(record, ['v', 'method', 'runtimeId', 'jobId'], 'stopJob request')
      if (!isRuntimeId(record.runtimeId)) fail('stopJob runtime id is malformed')
      if (!isJobId(record.jobId)) fail('stopJob job id is malformed')
      return { v: 2, method, runtimeId: record.runtimeId, jobId: record.jobId }
    case 'jobHistory':
      exactKeys(record, ['v', 'method', 'runtimeId', 'cursor'], 'jobHistory request')
      if (!isRuntimeId(record.runtimeId)) fail('jobHistory runtime id is malformed')
      return { v: 2, method, runtimeId: record.runtimeId, cursor: parseCursor(record.cursor, 'jobHistory cursor') }
    case 'jobLog':
      exactKeys(record, ['v', 'method', 'runtimeId', 'jobId', 'cursor'], 'jobLog request')
      if (!isRuntimeId(record.runtimeId)) fail('jobLog runtime id is malformed')
      if (!isJobId(record.jobId)) fail('jobLog job id is malformed')
      return { v: 2, method, runtimeId: record.runtimeId, jobId: record.jobId, cursor: parseCursor(record.cursor, 'jobLog cursor') }
    case 'getLimits':
      exactKeys(record, ['v', 'method'], 'getLimits request')
      return { v: 2, method }
    case 'setLimits':
      exactKeys(record, ['v', 'method', 'limits'], 'setLimits request')
      return { v: 2, method, limits: parseOutputLimits(record.limits) }
    case 'getSwapSettings':
      exactKeys(record, ['v', 'method', 'sessionId'], 'getSwapSettings request')
      return { v: 2, method, sessionId: record.sessionId === null ? null : sessionIdOf(record.sessionId, 'getSwapSettings sessionId') }
    case 'setSwapSettings':
      exactKeys(record, ['v', 'method', 'settings'], 'setSwapSettings request')
      return { v: 2, method, settings: parseSwapSettings(record.settings) }
    case 'listServices':
    case 'scanServices':
      exactKeys(record, ['v', 'method'], `${method} request`)
      return { v: 2, method }
    case 'addService':
      exactKeys(record, ['v', 'method', 'name', 'url', 'headers', 'defaultOn'], 'addService request')
      if (typeof record.defaultOn !== 'boolean') fail('addService defaultOn must be a boolean')
      if (typeof record.name !== 'string' || typeof record.url !== 'string') fail('addService name and url must be strings')
      for (const raw of arrayOf(record.headers, 'addService headers')) {
        const row = objectOf(raw, 'addService header')
        exactKeys(row, ['name', 'value'], 'addService header')
        if (typeof row.name !== 'string' || typeof row.value !== 'string') fail('addService header name and value must be strings')
      }
      return { v: 2, method, name: record.name, url: record.url, defaultOn: record.defaultOn, headers: (record.headers as Array<{ name: string, value: string }>).map(row => ({ name: row.name, value: row.value })) }
    case 'sessionServices.get':
      exactKeys(record, ['v', 'method', 'sessionId'], `${method} request`)
      return { v: 2, method, sessionId: sessionIdOf(record.sessionId, `${method} sessionId`) }
    case 'sessionServices.set':
      exactKeys(record, ['v', 'method', 'sessionId', 'registrationId', 'on'], `${method} request`)
      if (!isRegistrationId(record.registrationId) || typeof record.on !== 'boolean') fail(`${method} requires a registrationId and boolean on`)
      return { v: 2, method, sessionId: sessionIdOf(record.sessionId, `${method} sessionId`), registrationId: record.registrationId, on: record.on }
    case 'addHostService':
      exactKeys(record, ['v', 'method', 'name', 'defaultOn'], `${method} request`)
      if (typeof record.name !== 'string' || typeof record.defaultOn !== 'boolean') fail(`${method} requires a name and boolean defaultOn`)
      return { v: 2, method, name: record.name, defaultOn: record.defaultOn }
    case 'removeService':
      exactKeys(record, ['v', 'method', 'name'], `${method} request`)
      if (typeof record.name !== 'string') fail(`${method} name must be a string`)
      return { v: 2, method, name: record.name }
    case 'serviceSections.set':
      exactKeys(record, ['v', 'method', 'sessionId', 'registrationId', 'sectionId', 'order', 'include'], `${method} request`)
      if (!isRegistrationId(record.registrationId) || !isSectionId(record.sectionId) || typeof record.include !== 'boolean') fail(`${method} requires a registrationId, a sectionId and boolean include`)
      // The order is checked with the whole sequence, so a bad one is answered with the fixed text (R9).
      return { v: 2, method, sessionId: sessionIdOf(record.sessionId, `${method} sessionId`), registrationId: record.registrationId, sectionId: record.sectionId, order: record.order as number, include: record.include }
    case 'serviceSections.update':
      exactKeys(record, ['v', 'method', 'sessionId', 'registrationId'], `${method} request`)
      if (!isRegistrationId(record.registrationId)) fail(`${method} registrationId is malformed`)
      return { v: 2, method, sessionId: sessionIdOf(record.sessionId, `${method} sessionId`), registrationId: record.registrationId }
    case 'setSectionDefault':
      exactKeys(record, ['v', 'method', 'name', 'sectionId', 'order', 'include'], `${method} request`)
      if (typeof record.name !== 'string' || !isSectionId(record.sectionId) || typeof record.include !== 'boolean') fail(`${method} requires a name, a sectionId and boolean include`)
      if (record.order !== null && !isOrder(record.order)) fail(`${method} order must be null or an integer from 0 to 9999`)
      return { v: 2, method, name: record.name, sectionId: record.sectionId, order: record.order, include: record.include }
    case 'slots.get':
    case 'slots.check':
    case 'serviceSections.get':
      exactKeys(record, ['v', 'method', 'sessionId'], `${method} request`)
      return { v: 2, method, sessionId: sessionIdOf(record.sessionId, `${method} sessionId`) }
    case 'slots.apply':
      exactKeys(record, ['v', 'method', 'sessionId', 'slots'], 'slots.apply request')
      return { v: 2, method, sessionId: sessionIdOf(record.sessionId, 'slots.apply sessionId'), slots: parseSlotInputs(record.slots) }
    default:
      fail('management request method is unknown')
  }
}

export function parseLogQuery(value: unknown): LogQuery {
  const record = objectOf(value, 'log query')
  if (Object.hasOwn(record, 'ref')) {
    exactKeys(record, ['ref', 'cursor'], 'ref log query')
    const parsed = parseRef(record.ref)
    if (record.cursor !== null && typeof record.cursor !== 'string') fail('log cursor must be a string or null')
    return { ref: `${parsed.shortId}/${parsed.executionId}`, cursor: record.cursor }
  }
  exactKeys(record, ['runtimeId', 'source', 'executionId', 'cursor'], 'log query')
  if (!isRuntimeId(record.runtimeId)) fail('log query runtime id is malformed')
  if (record.source !== 'runtime' && record.source !== 'launcher') fail('log source is unknown')
  if (record.executionId !== null && !isExecutionId(record.executionId)) fail('log execution id is malformed')
  if (record.cursor !== null && typeof record.cursor !== 'string') fail('log cursor must be a string or null')
  return { runtimeId: record.runtimeId, source: record.source, executionId: record.executionId, cursor: record.cursor }
}

export function parseLogRecord(value: unknown): LogRecord {
  const record = objectOf(value, 'log record')
  exactKeys(record, ['v', 'time', 'runtimeId', 'executionId', 'kind', 'text'], 'log record')
  if (record.v !== 1) fail('log record has an unsupported version')
  if (!isRuntimeId(record.runtimeId)) fail('log record runtime id is malformed')
  if (record.executionId !== null && !isExecutionId(record.executionId)) fail('log record execution id is malformed')
  if (record.kind !== 'stdout' && record.kind !== 'stderr' && record.kind !== 'lifecycle' && record.kind !== 'internal_error') {
    fail('log record kind is unknown')
  }
  if (typeof record.text !== 'string') fail('log record text must be a string')
  return {
    v: 1,
    time: timestampOf(record.time, 'log record time'),
    runtimeId: record.runtimeId,
    executionId: record.executionId,
    kind: record.kind,
    text: record.text,
  }
}

const encoder = new TextEncoder()
const decoder = new TextDecoder()

/** UTF-8 byte length used by every budget in this feature (browser-safe). */
export function utf8Bytes(value: string): number {
  return encoder.encode(value).length
}

/** Cut a string to at most `limit` UTF-8 bytes without splitting a character. */
export function truncateUtf8(value: string, limit: number): string {
  if (limit <= 0) return ''
  const encoded = encoder.encode(value)
  if (encoded.length <= limit) return value
  let end = limit
  while (end > 0 && ((encoded[end] ?? 0) & 0xc0) === 0x80) end -= 1
  return decoder.decode(encoded.subarray(0, end))
}
