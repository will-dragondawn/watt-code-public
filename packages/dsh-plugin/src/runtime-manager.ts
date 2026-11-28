/**
 * Host-side runtime lifecycle: explicit create, selection, stop, execution
 * admission, crash handling and the hourly dead-residue sweep.
 *
 * A runtime exists in exactly one of `new`, `in-use` or `dead`. Creation never
 * binds; only an explicit select moves a session onto a new instance, and a
 * switch stops the old instance after the destructive confirmation. Nothing is
 * rebuilt automatically: an unusable runtime is marked dead, the selection is
 * cleared and a fixed notice is queued.
 */

import { randomUUID } from 'node:crypto'
import { existsSync, lstatSync, realpathSync, unlinkSync } from 'node:fs'
import { mkdir, writeFile } from 'node:fs/promises'
import { homedir, tmpdir } from 'node:os'
import { dirname, isAbsolute, join } from 'node:path'
import { execFile, spawn, type ChildProcess } from 'node:child_process'
import type {
  CellResult,
  ExecutionId,
  JobEnded,
  JobHistoryPage,
  JobId,
  JobLogPage,
  JobSummary,
  LogPage,
  LogQuery,
  Notice,
  ProcessIdentity,
  Registry,
  RuntimeId,
  RuntimeRecord,
  RuntimeSandbox,
  RuntimeSummary,
  SessionSandboxMode,
  HostServiceRecord,
  InstructionsState,
  ServiceListing,
  ServiceRecord,
  ServicesReply,
  SessionServicesReply,
  RegistrationId,
  UrlServiceRecord,
} from './runtime-protocol.js'
import {
  credentialKeyOf,
  headerProblems,
  newRegistrationId,
  serviceNameProblem,
  serviceOf,
  allowedServices,
  serviceProblem,
  staleServices,
  newExecutionId,
  newNoticeId,
  newRuntimeId,
  parseInstructions,
  parseRef,
  runtimeShortId,
} from './runtime-protocol.js'
import type { RegistryStore } from './runtime-registry.js'
import { LauncherLog, readLauncherLogPage, readRuntimeLogPage } from './runtime-log.js'
import { RuntimeConnection, TimeoutError } from './runtime-socket.js'
import { readJobHistory, readJobLog } from './job-history.js'
import { killConfirmedGroup, queryIdentity, sameIdentity, type IdentityLookup } from './process-identity.js'
import { scrubbedParentEnv } from '@deepseek-ai/dsh-subprocess'
import { worktreeGitRoots } from './worktree-roots.js'
import { ServiceRelay, relaySocketPath } from './service-relay.js'
import { HOST_SERVICE_MESSAGES, HostOffers } from './host-services.js'
import { prepareToolPath } from './tool-path.js'

export const SECTION_DEFAULT_MESSAGES = {
  taken: (order: number, name: string, sectionId: string) => `order ${String(order)} is already the default order of service ${name}/${sectionId}`,
} as const

export class ManagerError extends Error {
  constructor(readonly code: import('./runtime-protocol.js').ManagementErrorCode, message: string) {
    super(message)
    this.name = 'ManagerError'
  }
}

export interface SandboxLike {
  confine(
    argv: readonly string[],
    policy: { mode: 'workspace-write', workspaceRoot: string, additionalWritableRoots?: readonly string[], sessionId?: string },
  ): Promise<{ argv: string[], enforcement: 'full' | 'partial' }>
}

/** The part of DSH's `ctx.sandboxPolicy` the host reads: the session's current mode. */
export interface SandboxPolicyLike {
  resolve(request: { session: unknown }): { mode: SessionSandboxMode }
}

/** The part of DSH's `ctx.credentials` the manager uses (record half only). */
export interface CredentialsLike {
  readRecord(key: string): Promise<{ kind: string, payload?: unknown } | undefined>
  modifyRecord(key: string, mutate: (current: unknown) => Promise<{ kind: 'grant', payload: unknown }>): Promise<unknown>
  deleteRecord(key: string): Promise<void>
}

/** The stored form of one registration's header values: header name lowercased -> value. */
interface HeaderValues { v: 1, headers: Record<string, string> }

/** The header values of one registration, or null when its record is missing or not one this version wrote. */
export async function readHeaderValues(credentials: CredentialsLike, service: UrlServiceRecord): Promise<Record<string, string> | null> {
  const record = await credentials.readRecord(credentialKeyOf(service.registrationId))
  const payload = record?.kind === 'grant' ? record.payload as { v?: unknown, headers?: unknown } | null | undefined : undefined
  const headers = payload?.v === 1 ? payload.headers : undefined
  if (typeof headers !== 'object' || headers === null || Object.values(headers).some(value => typeof value !== 'string')) return null
  return headers as HeaderValues['headers']
}

export interface ManagerConfig {
  /** Absolute Python 3.14 executable. */
  python: string
  /** Absolute path of watt_code_runtime/server.py. */
  scriptPath: string
  /** Absolute path of the host identity.py helper. */
  identityScriptPath: string
  /** Resolved DSH_HOME that owns this host. */
  dshHome: string
  /** Fixed socket directory; production always passes the documented path. */
  socketRoot?: string
  /** Session working-directory lookup used before the preset has run. */
  sessionCwd?: (sessionId: string) => string | undefined
  /**
   * The session's directory when no live session exists: a restart leaves every
   * session without a header until someone opens it, and a runtime can still be
   * created for it. Resolved once per session and remembered.
   */
  sessionCwdResolve?: (sessionId: string) => Promise<string | undefined>
  /** The session's current sandbox mode; undefined when the session is not live in this host (runtime-permissions R1). */
  sessionMode: (sessionId: string) => SessionSandboxMode | undefined
  /**
   * The mode of a session nobody has opened since the host started, read from its
   * stored log (runtime-quick-bind binds such sessions). Never used for a loaded
   * session: there the policy is the only source, and its absence refuses.
   */
  sessionModeResolve?: (sessionId: string) => Promise<SessionSandboxMode | undefined>
  /** Whether the session is loaded in this host; only an unloaded one may read its log. */
  sessionLoaded?: (sessionId: string) => boolean
  /** Test seam: replace the libproc lookup; production omits it. */
  identityLookup?: (pid: number) => Promise<IdentityLookup>
  /** Test seam: sweep cadence; production uses the documented hourly value. */
  sweepIntervalMs?: number
}

export const FIXED_SOCKET_ROOT = '/opt/wc'
export const SWEEP_INTERVAL_MS = 60 * 60 * 1000
const SOCKET_LIMIT_BYTES = 104
const STARTUP_DEADLINE_MS = 10_000
const STOP_CONFIRM_MS = 2000
/** How long an explicit stop waits for the runtime to end its sh commands and exit. */
const STOP_TERM_MS = 1000
// After a dropped connection: 5 checks over ~2 s to see the process exit be reaped.
const LOST_CHECKS = 5
const LOST_CHECK_GAP_MS = 500
/** How soon the panel lists again while a cancelled background call is still ending. */
/** Reconnect attempts after a loss that did not prove death (job notices must keep flowing). */
const RECONNECT_TRIES = 5
const RECONNECT_GAP_MS = 1000
const RUNTIME_HOME = 'watt-code-runtimes'
/** The plugin's tools for the runtime's PATH, shared by all runtimes of this DSH_HOME. */
const TOOL_BIN = 'bin'
/** Generated service modules and the per-runtime manifests; host-owned, outside every runtime's writable roots. */
const SERVICE_HOME = join('watt-code', 'services')
const SCAN_TIMEOUT_MS = 60_000
/** Same literal as service_scan.py's GENERATOR_VERSION: the generated directory is `<digest>-g<N>`. */
export const SERVICE_GENERATOR_VERSION = 1

/** instructions: present exactly when the scan read the function list (service-instructions R4). */
type ScanResult =
  | { ok: true, digest: string, functions: number, title: string | null, version: string | null, instructions?: InstructionsState }
  /** digest: what the scan saw; null when it could not read the service. */
  | { ok: false, error: string, digest: string | null, instructions?: InstructionsState }

function parseScanResult(stdout: string): ScanResult {
  try {
    const value = JSON.parse(stdout.trim()) as Record<string, unknown>
    // A malformed value throws, which is "no result" like any other unreadable line.
    const instructions = Object.hasOwn(value, 'instructions') ? { instructions: parseInstructions(value.instructions) } : {}
    if (value.ok === true && typeof value.digest === 'string' && /^[0-9a-f]{64}$/.test(value.digest) && typeof value.functions === 'number') {
      return {
        ok: true,
        digest: value.digest,
        functions: value.functions,
        title: typeof value.title === 'string' ? value.title : null,
        version: typeof value.version === 'string' ? value.version : null,
        ...instructions,
      }
    }
    if (value.ok === false && typeof value.error === 'string') {
      return { ok: false, error: value.error, digest: typeof value.digest === 'string' && /^[0-9a-f]{64}$/.test(value.digest) ? value.digest : null, ...instructions }
    }
  } catch { /* reported below */ }
  return { ok: false, error: 'the scan process gave no result', digest: null }
}

type Admission =
  | { kind: 'ready', record: RuntimeRecord, handle: RuntimeHandle }
  | { kind: 'no_selection' | 'dead_not_executed' | 'busy' }
  | { kind: 'permission_changed', sandbox: RuntimeSandbox }

interface RuntimeHandle {
  id: RuntimeId
  cwd: string
  dir: string
  socketPath: string
  connection?: RuntimeConnection
  process?: ChildProcess
  launcher: LauncherLog
  inFlight?: ExecutionId
  inFlightFromStatus?: boolean
  start?: Promise<void>
  spawnError?: Error
  settled?: Promise<unknown>
}

function errnoOf(error: unknown): string | undefined {
  return typeof error === 'object' && error !== null && 'code' in error ? String(error.code) : undefined
}

function realpathOrAbsolute(path: string): string {
  try {
    return realpathSync(path)
  } catch {
    return path
  }
}

/** Resolve DSH_HOME the same way the target runtime does. */
export function resolveDshHome(): string {
  const configured = process.env.DSH_HOME
  return realpathOrAbsolute(configured === undefined || configured === '' ? join(homedir(), '.dsh') : configured)
}

export const OWNER_SOCKET_COMMAND = 'sudo mkdir -m 700 /opt/wc && sudo chown "$USER" /opt/wc'

/**
 * Validate the owner-precreated socket root and return its real path.
 * Throws a ManagerError with the exact owner command on every mismatch.
 */
export function validateSocketRoot(root: string = FIXED_SOCKET_ROOT): string {
  const hint = ` Ask the owner to run: ${OWNER_SOCKET_COMMAND}`
  const currentUid = typeof process.getuid === 'function' ? process.getuid() : undefined
  if (currentUid === undefined) throw new ManagerError('BAD_REQUEST', 'the current user id is unavailable')
  let info
  try {
    info = lstatSync(root)
  } catch {
    throw new ManagerError('BAD_REQUEST', `socket directory ${root} is missing.${hint}`)
  }
  if (info.isSymbolicLink() || !info.isDirectory()) {
    throw new ManagerError('BAD_REQUEST', `socket directory ${root} must be a real directory, not a symlink or file.${hint}`)
  }
  if (info.uid !== currentUid) {
    throw new ManagerError('BAD_REQUEST', `socket directory ${root} must be owned by uid ${String(currentUid)}.${hint}`)
  }
  if ((info.mode & 0o777) !== 0o700) {
    throw new ManagerError('BAD_REQUEST', `socket directory ${root} must have mode 0700.${hint}`)
  }
  const real = realpathSync(root)
  if (real !== root) throw new ManagerError('BAD_REQUEST', `socket directory ${root} must not resolve elsewhere (${real}).${hint}`)
  return real
}

function socketPathFor(root: string, id: RuntimeId): string {
  const path = join(root, `${id}.sock`)
  if (Buffer.byteLength(path, 'utf8') >= SOCKET_LIMIT_BYTES) {
    throw new ManagerError('BAD_REQUEST', `runtime socket path is too long: ${path}`)
  }
  return path
}

function lookupSocket(path: string): boolean {
  try {
    return lstatSync(path).isSocket()
  } catch {
    return false
  }
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : 'runtime operation failed'
}

/** One adapter over the durable registry and the in-memory process handles. */
export class RuntimeManager {
  private readonly handles = new Map<RuntimeId, RuntimeHandle>()
  private readonly sessionCwds = new Map<string, string>()
  private readonly identities = new Map<string, { runtimeId: RuntimeId, executionId: ExecutionId }>()
  private readonly dshHome: string
  private readonly socketRoot: string
  private readonly relay: ServiceRelay
  /** The host services plugins offer now (host-services R1); memory only. */
  readonly offers = new HostOffers()
  private relayStarting: Promise<void> | undefined
  private mutationTail: Promise<unknown> = Promise.resolve()
  private sweepTimer: NodeJS.Timeout | undefined
  /** Per session: its selection changed to the carried value; never another session's. */
  private readonly selectionListeners = new Set<(sessionId: string, current: RuntimeId | null) => void>()
  /** The runtime set changed (create/stop/death/offers): every client re-reads the list. */
  private readonly runtimesListeners = new Set<() => void>()
  /** The last value emitted per session, so an unchanged selection is not an event. */
  private readonly emittedSelections = new Map<string, RuntimeId | null>()
  private readonly jobsListeners = new Set<() => void>()
  private readonly jobEndedListeners = new Set<(sessionId: string) => void>()
  private disposed = false

  constructor(
    private readonly store: RegistryStore,
    private readonly sandbox: SandboxLike,
    private readonly credentials: CredentialsLike,
    private readonly config: ManagerConfig,
  ) {
    this.dshHome = realpathOrAbsolute(config.dshHome)
    this.socketRoot = config.socketRoot ?? FIXED_SOCKET_ROOT
    this.relay = new ServiceRelay({
      service: name => serviceOf(this.store.snapshot().services, name),
      headerValues: service => readHeaderValues(this.credentials, service),
      sessionOf: runtimeId => Object.values(this.store.snapshot().bindings).find(binding => binding.runtimeId === runtimeId)?.sessionId,
      hostOffer: name => this.offers.get(name),
    }, relaySocketPath(this.socketRoot, this.dshHome))
    // R11: the panel's addable list follows the offers; nothing is scanned and no runtime changes.
    this.offers.subscribe(() => { this.emitRuntimesChanged() })
  }

  /** Subscribe to each session's real selection change; the returned function unsubscribes. */
  subscribeSelection(listener: (sessionId: string, current: RuntimeId | null) => void): () => void {
    this.selectionListeners.add(listener)
    return () => { this.selectionListeners.delete(listener) }
  }

  /** Subscribe to "the runtime set changed"; the returned function unsubscribes (R7: not a selection event). */
  subscribeRuntimes(listener: () => void): () => void {
    this.runtimesListeners.add(listener)
    return () => { this.runtimesListeners.delete(listener) }
  }

  /** Subscribe to "some runtime's job list or running cell changed"; the returned function unsubscribes. */
  subscribeJobs(listener: () => void): () => void {
    this.jobsListeners.add(listener)
    return () => { this.jobsListeners.delete(listener) }
  }

  /**
   * Subscribe to "this session may have job notices to deliver": fired for each
   * job_ended event and when a (re)connect's status shows unacknowledged ends.
   * The listener reads the authoritative list with pendingJobEnds.
   */
  subscribeJobEnded(listener: (sessionId: string) => void): () => void {
    this.jobEndedListeners.add(listener)
    // A new subscriber (the preset, after a host start) may have missed pokes:
    // poke every bound session once; delivery itself reads the runtime's list.
    for (const binding of Object.values(this.store.snapshot().bindings)) {
      if (binding.runtimeId !== null) listener(binding.sessionId)
    }
    return () => { this.jobEndedListeners.delete(listener) }
  }

  /** The session's current binding, or null when it has none. */
  selectionOf(sessionId: string): RuntimeId | null {
    return this.store.snapshot().bindings[sessionId]?.runtimeId ?? null
  }

  /** The unacknowledged job ends of the session's runtime: the one source of truth. */
  async pendingJobEnds(sessionId: string): Promise<{ runtimeId: RuntimeId, ended: JobEnded[] } | undefined> {
    const runtimeId = this.store.snapshot().bindings[sessionId]?.runtimeId
    if (runtimeId === undefined || runtimeId === null) return undefined
    const record = this.store.snapshot().runtimes[runtimeId]
    if (record === undefined || record.state !== 'in-use') return undefined
    const handle = this.handle(record)
    try {
      await this.connect(handle)
      const status = await handle.connection?.status()
      return status === undefined ? undefined : { runtimeId, ended: status.ended }
    } catch {
      return undefined // unreachable: the next connection pokes again
    }
  }

  /** Connect every runtime a session is bound to, so their job ends reach the host. */
  async connectBound(): Promise<void> {
    const registry = this.store.snapshot()
    await Promise.all(Object.values(registry.bindings).map(async (binding) => {
      if (binding.runtimeId === null) return
      const record = registry.runtimes[binding.runtimeId]
      if (record === undefined || record.state !== 'in-use') return
      await this.connect(this.handle(record)).catch(() => undefined)
    }))
  }

  /** The user's panel stop for one background job; the runtime reports it as "stopped". */
  async stopJob(runtimeId: RuntimeId, jobId: JobId): Promise<void> {
    const record = this.store.snapshot().runtimes[runtimeId]
    if (record === undefined || record.state === 'dead') throw new ManagerError('BAD_REQUEST', 'runtime is not running')
    const handle = this.handle(record)
    try {
      await this.connect(handle)
    } catch {
      throw new ManagerError('UNREACHABLE', 'runtime cannot be reached')
    }
    const reply = await handle.connection?.killJob(jobId)
    if (reply?.type === 'error') throw new ManagerError('BAD_REQUEST', `job ${jobId} is not running`)
    if (reply?.type !== 'ok') throw new ManagerError('UNREACHABLE', 'runtime did not confirm the stop')
    this.emitJobsChanged()
  }

  /** A page of the runtime's past and running jobs, newest first (works for dead runtimes too). */
  jobHistory(runtimeId: RuntimeId, cursor: string | null): JobHistoryPage {
    if (this.store.snapshot().runtimes[runtimeId] === undefined) throw new ManagerError('BAD_REQUEST', 'runtime is not registered')
    return readJobHistory(this.runtimeDir(runtimeId), cursor)
  }

  /** A page of one job's lines from the runtime's commands.log. */
  jobLog(runtimeId: RuntimeId, jobId: JobId, cursor: string | null): JobLogPage {
    if (this.store.snapshot().runtimes[runtimeId] === undefined) throw new ManagerError('BAD_REQUEST', 'runtime is not registered')
    return readJobLog(this.runtimeDir(runtimeId), jobId, cursor)
  }

  /** Tell the runtime these job notices were delivered. */
  async acknowledgeJobNotices(runtimeId: RuntimeId, jobIds: JobId[]): Promise<void> {
    const connection = this.handles.get(runtimeId)?.connection
    if (connection === undefined || connection.closed) return
    await connection.ackJobNotices(jobIds).catch(() => undefined)
  }

  /** Running background jobs of the session's runtime; undefined when it cannot be reached. */
  async runningJobs(sessionId: string): Promise<JobSummary[] | undefined> {
    const registry = this.store.snapshot()
    const binding = registry.bindings[sessionId]
    if (binding === undefined || binding.runtimeId === null) return undefined
    const record = registry.runtimes[binding.runtimeId]
    if (record === undefined || record.state !== 'in-use') return undefined
    const handle = this.handle(record)
    try {
      await this.connect(handle)
      return (await handle.connection?.status())?.jobs
    } catch {
      return undefined
    }
  }

  private emitJobEnded(runtimeId: RuntimeId, ended: JobEnded[]): void {
    if (ended.length === 0) return
    this.emitJobsChanged()
    const binding = Object.values(this.store.snapshot().bindings).find(item => item.runtimeId === runtimeId)
    if (binding === undefined) return // stays in the runtime's ended list until a session binds it
    for (const listener of this.jobEndedListeners) listener(binding.sessionId)
  }

  /**
   * The registered services with each header's set/missing state (values
   * never leave the host), and the offered host services not registered under
   * their name (host-services R2).
   */
  async listServices(): Promise<ServicesReply> {
    const registered = this.store.snapshot().services
    const services = await Promise.all(Object.values(registered).map(async (service): Promise<ServiceListing> => {
      if (service.kind === 'host') return service
      const values = service.headers.length === 0 ? {} : await readHeaderValues(this.credentials, service).catch(() => null)
      const headers = service.headers.map(header => ({ name: header.name, set: typeof values?.[header.name.toLowerCase()] === 'string' && values[header.name.toLowerCase()] !== '' }))
      return { ...service, headers }
    }))
    return { services, offers: this.offers.list().filter(offer => !Object.hasOwn(registered, offer.name)) }
  }

  /**
   * Register a service and scan it once. There is no edit: remove and add again.
   * The header values go into one credential record of this registration
   * before the registry changes, and are removed again if the registry write fails.
   */
  async addService(name: string, url: string, headers: Array<{ name: string, value: string }>, defaultOn: boolean): Promise<ServicesReply> {
    const problem = serviceProblem(name, url)
    if (problem !== null) throw new ManagerError('BAD_REQUEST', problem)
    const rows = headerProblems(headers)
    const bad = rows.findIndex(row => row !== null)
    if (bad !== -1) throw new ManagerError('BAD_REQUEST', `header ${String(bad + 1)}: ${String(rows[bad])}`)
    const registrationId = newRegistrationId(randomUUID())
    const key = credentialKeyOf(registrationId)
    if (headers.length > 0) {
      const values: HeaderValues = { v: 1, headers: Object.fromEntries(headers.map(header => [header.name.toLowerCase(), header.value])) }
      try {
        await this.credentials.modifyRecord(key, () => Promise.resolve({ kind: 'grant', payload: values }))
      } catch {
        throw new ManagerError('BAD_REQUEST', 'the header values could not be stored in the DSH credential store')
      }
    }
    try {
      await this.store.mutate((registry) => {
        if (serviceOf(registry.services, name) !== undefined) throw new ManagerError('BAD_REQUEST', `a service named "${name}" is already registered`)
        const record: UrlServiceRecord = { v: 6, defaultOn, kind: 'url', name, registrationId, url, headers: headers.map(header => ({ name: header.name })), addedAt: new Date().toISOString(), scan: null, instructions: null, sectionDefaults: {} }
        return { ...registry, services: { ...registry.services, [name]: record } }
      })
    } catch (error) {
      if (headers.length > 0) await this.credentials.deleteRecord(key).catch(() => undefined)
      throw error
    }
    await this.scanService(name)
    this.emitRuntimesChanged()
    return this.listServices()
  }

  /** host-services R3: register an offered host service under its name and scan it once, as addService does. */
  async addHostService(name: string, defaultOn: boolean): Promise<ServicesReply> {
    const problem = serviceNameProblem(name)
    if (problem !== null) throw new ManagerError('BAD_REQUEST', problem)
    if (this.offers.get(name) === undefined) throw new ManagerError('BAD_REQUEST', HOST_SERVICE_MESSAGES.notOffered(name))
    const registrationId = newRegistrationId(randomUUID())
    await this.store.mutate((registry) => {
      if (serviceOf(registry.services, name) !== undefined) throw new ManagerError('BAD_REQUEST', `a service named "${name}" is already registered`)
      const record: HostServiceRecord = { v: 6, defaultOn, kind: 'host', name, registrationId, addedAt: new Date().toISOString(), scan: null, instructions: null, sectionDefaults: {} }
      return { ...registry, services: { ...registry.services, [name]: record } }
    })
    await this.scanService(name)
    this.emitRuntimesChanged()
    return this.listServices()
  }

  getSessionServices(sessionId: string): SessionServicesReply {
    const { services, sessionServices } = this.store.snapshot()
    const chosen = Object.hasOwn(sessionServices, sessionId) ? sessionServices[sessionId] : undefined
    return { services: Object.values(services).sort((a, b) => a.name < b.name ? -1 : a.name > b.name ? 1 : 0)
      .map(({ name, registrationId, defaultOn }) => ({ name, registrationId, on: chosen?.[registrationId] ?? defaultOn })) }
  }

  /** The registered services as stored now (synchronous: the system prompt is composed from it every step). */
  serviceRecords(): ServiceRecord[] {
    return Object.values(this.store.snapshot().services)
  }

  /** Whether this registration is the current one of its service and switched on for the session (service-instructions-prompt R8). */
  serviceOpen(sessionId: string, registrationId: RegistrationId): boolean {
    const { services, sessionServices } = this.store.snapshot()
    const service = Object.values(services).find(item => item.registrationId === registrationId)
    if (service === undefined) return false
    const chosen = Object.hasOwn(sessionServices, sessionId) ? sessionServices[sessionId] : undefined
    return chosen?.[registrationId] ?? service.defaultOn
  }

  /**
   * Set one section's global defaults (service-instructions-prompt R6). They
   * only seed sessions created later; no session is touched. Two sections may
   * not share a default order, so a new session's copy never collides with itself.
   */
  async setSectionDefault(name: string, sectionId: string, order: number | null, include: boolean): Promise<ServicesReply> {
    await this.store.mutate((registry) => {
      const service = serviceOf(registry.services, name)
      if (service === undefined) throw new ManagerError('BAD_REQUEST', `no service named "${name}" is registered`)
      const services = { ...registry.services }
      if (order !== null) {
        for (const other of Object.values(registry.services)) {
          // A default left by a section its service no longer hands out has no row to change it in:
          // it gives up the number (if the section comes back, it has no default order).
          const offered = other.instructions !== null && 'sections' in other.instructions ? new Set(other.instructions.sections.map(section => section.id)) : null
          for (const [id, preset] of Object.entries(other.sectionDefaults)) {
            if (preset.order !== order || (other.name === name && id === sectionId)) continue
            if (offered === null || offered.has(id)) throw new ManagerError('BAD_REQUEST', SECTION_DEFAULT_MESSAGES.taken(order, other.name, id))
            const holder = services[other.name] ?? other
            services[other.name] = { ...holder, sectionDefaults: { ...holder.sectionDefaults, [id]: { ...preset, order: null } } }
          }
        }
      }
      const mine = services[name] ?? service
      services[name] = { ...mine, sectionDefaults: { ...mine.sectionDefaults, [sectionId]: { order, include } } }
      return { ...registry, services }
    })
    this.emitRuntimesChanged()
    return this.listServices()
  }

  async setSessionService(sessionId: string, registrationId: RegistrationId, on: boolean): Promise<SessionServicesReply> {
    await this.store.mutate(registry => {
      const { sessionServices } = registry
      const chosen = Object.hasOwn(sessionServices, sessionId) ? sessionServices[sessionId] : undefined
      return { ...registry, sessionServices: { ...sessionServices, [sessionId]: { ...chosen, [registrationId]: on } } }
    })
    return this.getSessionServices(sessionId)
  }

  async removeService(name: string): Promise<ServicesReply> {
    let removed: ServiceRecord | undefined
    await this.store.mutate((registry) => {
      removed = serviceOf(registry.services, name)
      const services = Object.fromEntries(Object.entries(registry.services).filter(([key]) => key !== name))
      return { ...registry, services }
    })
    // Only this registration's own record: a same-named service added later has its own.
    this.emitRuntimesChanged()
    // A host service has no credentials; its offer stays (R4).
    if (removed !== undefined && removed.kind === 'url' && removed.headers.length > 0) {
      const key = credentialKeyOf(removed.registrationId)
      try {
        await this.credentials.deleteRecord(key)
      } catch {
        // The service is gone either way; the user is told what is left behind.
        throw new ManagerError('BAD_REQUEST', `service "${name}" was removed, but its header values could not be deleted from the DSH credential store (record ${key})`)
      }
    }
    return this.listServices()
  }

  /** Scan every registered service; one service's failure does not touch the others. */
  async scanServices(): Promise<ServicesReply> {
    await this.scanAll()
    return this.listServices()
  }

  private async scanAll(): Promise<ServiceRecord[]> {
    await Promise.all(Object.keys(this.store.snapshot().services).map(name => this.scanService(name)))
    return Object.values(this.store.snapshot().services)
  }

  private serviceRoot(): string {
    return join(this.dshHome, SERVICE_HOME)
  }

  private async scanService(name: string): Promise<void> {
    const scanned = serviceOf(this.store.snapshot().services, name)
    if (scanned === undefined) return
    const result = await this.runScan(scanned.name, scanned.registrationId)
    const at = new Date().toISOString()
    const seen = (service: ServiceRecord): string => JSON.stringify([{ ...service.scan, at }, service.instructions])
    const before = seen(scanned)
    const next = await this.store.mutate((registry) => {
      const current = serviceOf(registry.services, name)
      // Removed, or removed and added again, while the scan ran: this result is not its.
      if (current === undefined || current.registrationId !== scanned.registrationId) return registry
      const scan: ServiceRecord['scan'] = result.ok
        ? { at, ok: true, digest: result.digest, functions: result.functions, title: result.title, version: result.version }
        : { at, ok: false, error: result.error, digest: result.digest ?? current.scan?.digest ?? null }
      // A scan that did not read the function list keeps the instructions of the last one that did (R4).
      const instructions = result.instructions === undefined ? current.instructions : result.instructions
      return { ...registry, services: { ...registry.services, [name]: { ...current, scan, instructions } } }
    })
    // Tell the clients only when the outcome differs from the one this scan started from.
    const after = serviceOf(next.services, name)
    if (after !== undefined && after.registrationId === scanned.registrationId && seen(after) !== before) this.emitRuntimesChanged()
  }

  /** One scan process under the write rules: it reaches the service through the relay and writes only the service root. */
  private async runScan(name: string, registrationId: ServiceRecord['registrationId']): Promise<ScanResult> {
    try {
      try {
        await this.ensureRelay()
      } catch (error) {
        return { ok: false, error: `cannot read the service: the service relay is not running: ${messageOf(error)}`, digest: null }
      }
      await mkdir(this.serviceRoot(), { recursive: true, mode: 0o700 })
      const out = realpathSync(this.serviceRoot())
      const argv = [this.config.python, '-I', join(dirname(this.config.scriptPath), 'service_scan.py'), '--relay', this.relay.socketPath, '--name', name, '--registration', registrationId, '--out', out]
      const confined = await this.sandbox.confine(argv, { mode: 'workspace-write', workspaceRoot: out, additionalWritableRoots: [] })
      if (confined.enforcement !== 'full') return { ok: false, error: 'sandbox enforcement is partial; the scan was not started', digest: null }
      const [program, ...programArgs] = confined.argv
      if (program === undefined) return { ok: false, error: 'sandbox returned an empty argv', digest: null }
      return await new Promise<ScanResult>((resolve) => {
        // No output cap: the result carries the instruction texts, which have no size limit, and
        // the default 1 MiB would fail the function scan along with them.
        execFile(program, programArgs, { cwd: out, env: scrubbedParentEnv(), timeout: SCAN_TIMEOUT_MS, killSignal: 'SIGKILL', encoding: 'utf8', maxBuffer: Infinity }, (error, stdout) => {
          if (error !== null && error.killed === true) resolve({ ok: false, error: 'cannot read the service: the scan did not finish in 60 seconds', digest: null })
          else resolve(parseScanResult(stdout))
        })
      })
    } catch (error) {
      return { ok: false, error: messageOf(error), digest: null }
    }
  }

  /** Remember the session's working directory before any create/execute. */
  ensureSession(sessionId: string, cwd: string): void {
    this.sessionCwds.set(sessionId, managerCwd(cwd))
  }

  /** Start the hourly sweep and run it once; the manager owns the timer. */
  startSweep(): void {
    if (this.sweepTimer !== undefined) return
    this.sweepTimer = setInterval(() => { void this.sweepDeadRuntimes().catch(() => undefined) }, this.config.sweepIntervalMs ?? SWEEP_INTERVAL_MS)
    this.sweepTimer.unref()
  }

  /** Start the service relay on its fixed socket; runtimes and scans reach services only through it. */
  /**
   * Start the relay unless it is listening; tried again before every scan and
   * every new runtime, so a socket root fixed after the host started takes effect.
   * The error carries the owner's fix (validateSocketRoot).
   */
  async ensureRelay(): Promise<void> {
    if (this.disposed || this.relay.running) return
    this.relayStarting ??= (async () => {
      validateSocketRoot(this.socketRoot)
      if (Buffer.byteLength(this.relay.socketPath, 'utf8') >= SOCKET_LIMIT_BYTES) throw new ManagerError('BAD_REQUEST', `relay socket path is too long: ${this.relay.socketPath}`)
      await this.relay.start()
    })().finally(() => { this.relayStarting = undefined })
    await this.relayStarting
  }

  dispose(): void {
    void this.relay.close()
    this.disposed = true
    if (this.sweepTimer !== undefined) clearInterval(this.sweepTimer)
    this.sweepTimer = undefined
    for (const handle of this.handles.values()) handle.connection?.close()
    this.handles.clear()
  }

  /** Create one unbound runtime for the session's coding directory. */
  create(sessionId: string): Promise<RuntimeSummary> {
    return this.serialized(async () => {
      const loadedMode = this.config.sessionMode(sessionId)
      // The stored log is the cold session's source only; a loaded session whose
      // policy cannot answer is refused rather than read from its log.
      const mode = loadedMode ?? (this.config.sessionLoaded?.(sessionId) === true
        ? undefined
        : await this.config.sessionModeResolve?.(sessionId).catch(() => undefined))
      if (mode === undefined) throw new ManagerError('BAD_REQUEST', 'unknown session')
      if (mode === 'read-only') throw new ManagerError('BAD_REQUEST', "the session's permission is read-only; a runtime cannot start under it")
      await this.prepareCwd(sessionId)
      const cwd = this.cwdFor(sessionId)
      validateSocketRoot(this.socketRoot)
      const id = newRuntimeId(randomUUID())
      const dir = this.runtimeDir(id)
      const socketPath = socketPathFor(this.socketRoot, id)
      if (existsSync(socketPath)) {
        throw new ManagerError('BAD_REQUEST', `a socket for ${id} already exists; refusing to delete or reuse it`)
      }
      await mkdir(dir, { recursive: true, mode: 0o700 })
      const record: RuntimeRecord = {
        v: 5,
        id,
        cwd,
        createdAt: new Date().toISOString(),
        state: 'dead',
        process: null,
        services: {},
        sandbox: mode,
      }
      await this.store.mutate(registry => ({ ...registry, runtimes: { ...registry.runtimes, [id]: record } }))
      const handle = this.handle(record)
      try {
        await this.startRuntime(handle)
        // Save the identity before the handshake: a host crash during the
        // (up to 10 s) startup window must still leave a cleanable record.
        const identity = await this.identityOf(handle)
        await this.store.mutate(registry => ({
          ...registry,
          runtimes: { ...registry.runtimes, [id]: { ...registry.runtimes[id], process: identity } as RuntimeRecord },
        }))
        await this.waitReady(handle)
        await this.store.mutate(registry => ({
          ...registry,
          runtimes: {
            ...registry.runtimes,
            [id]: { ...registry.runtimes[id], state: 'new' } as RuntimeRecord,
          },
        }))
      } catch (error) {
        this.discardHandle(handle)
        await this.store.mutate(registry => ({
          ...registry,
          runtimes: { ...registry.runtimes, [id]: { ...registry.runtimes[id], process: null } as RuntimeRecord },
        })).catch(() => undefined)
        throw error instanceof ManagerError ? error : new ManagerError('UNREACHABLE', messageOf(error))
      }
      this.emitRuntimesChanged()
      return { id, cwd, sessionId: null, state: 'new', availability: 'idle', activeExecutionId: null, jobs: [], commandsLogPath: join(dir, 'commands.log'), staleServices: [], sandbox: mode, permissionChanged: null }
    })
  }

  /** Select an unbound new runtime, optionally switching away from the current one. */
  select(sessionId: string, runtimeId: RuntimeId, expectedCurrent: RuntimeId | null, discardConfirmed: boolean): Promise<void> {
    return this.serialized(async () => {
      await this.prepareCwd(sessionId)
      const registry = this.store.snapshot()
      const binding = registry.bindings[sessionId]
      const current = binding?.runtimeId ?? null
      if (current !== expectedCurrent) throw new ManagerError('SELECTION_CHANGED', 'the current selection changed; refresh and retry')
      if (current === runtimeId) return
      const target = registry.runtimes[runtimeId]
      if (target === undefined) throw new ManagerError('BAD_REQUEST', 'runtime is not registered')
      if (Object.values(registry.bindings).some(item => item.runtimeId === runtimeId)) {
        throw new ManagerError('BOUND', 'runtime is already bound to a session')
      }
      if (target.state !== 'new') throw new ManagerError('NOT_NEW', 'only a new runtime can be selected')
      if (target.cwd !== this.cwdFor(sessionId, registry)) {
        throw new ManagerError('CWD_MISMATCH', 'runtimes have different working directories')
      }
      const targetHandle = this.handle(target)
      try {
        await this.connect(targetHandle)
        const status = await targetHandle.connection?.status()
        if (status?.state === 'busy') throw new ManagerError('BUSY', 'target runtime is busy')
      } catch (error) {
        if (error instanceof ManagerError) throw error
        if (this.isDeadConnect(error)) {
          await this.markDeadUnlocked(target)
          throw new ManagerError('NOT_NEW', 'target runtime is no longer usable')
        }
        throw new ManagerError('UNREACHABLE', 'target runtime cannot be confirmed; handle it outside the panel')
      }
      if (current !== null) {
        if (!discardConfirmed) throw new ManagerError('CONFIRM_REQUIRED', 'switching permanently discards every variable in the current runtime')
        const source = registry.runtimes[current]
        if (source === undefined || source.state !== 'in-use') throw new ManagerError('BAD_REQUEST', 'current runtime is not in use')
        await this.ensureSourceIdle(source)
        await this.stopRecord(source)
      }
      // A session that had a binding before (stopped or crashed) is not a first
      // binding: only its rebind carries the lost-variables reminder (R7, AC-6).
      const bound = binding !== undefined
      const notice = this.notice(bound ? 'switched' : 'selected', current, runtimeId, bound ? 'lost' : 'empty')
      await this.store.mutate(state => {
        const live = state.bindings[sessionId]
        if ((live?.runtimeId ?? null) !== expectedCurrent) {
          throw new ManagerError('SELECTION_CHANGED', 'the current selection changed; refresh and retry')
        }
        const runtimes = { ...state.runtimes }
        if (current !== null) runtimes[current] = { ...runtimes[current], state: 'dead' } as RuntimeRecord
        runtimes[runtimeId] = { ...runtimes[runtimeId], state: 'in-use' } as RuntimeRecord
        return {
          ...state,
          runtimes,
          bindings: {
            ...state.bindings,
            [sessionId]: { v: 2, sessionId, runtimeId, pending: [...(live?.pending ?? []), notice] },
          },
        }
      })
      this.emitSelectionChanged(sessionId)
      this.emitRuntimesChanged()
    })
  }

  /**
   * Explicit stop: confirm identity and clear the selection. Nothing is queued
   * for the model (R7): the person already knows, and the next successful
   * rebind carries the variables reminder.
   */
  stop(runtimeId: RuntimeId): Promise<void> {
    return this.serialized(async () => {
      const registry = this.store.snapshot()
      const record = registry.runtimes[runtimeId]
      if (record === undefined) throw new ManagerError('BAD_REQUEST', 'runtime is not registered')
      if (record.state === 'dead') return
      await this.stopRecord(record)
      const owner = Object.values(registry.bindings).find(binding => binding.runtimeId === runtimeId)
      await this.store.mutate(state => {
      const runtimes = { ...state.runtimes, [runtimeId]: { ...state.runtimes[runtimeId], state: 'dead' } as RuntimeRecord }
      const bindings = { ...state.bindings }
      if (owner !== undefined) {
        const binding = bindings[owner.sessionId]
        if (binding !== undefined) {
          bindings[owner.sessionId] = { ...binding, runtimeId: null }
        }
      }
      return { ...state, runtimes, bindings }
    })
      if (owner !== undefined) this.emitSelectionChanged(owner.sessionId)
      this.emitRuntimesChanged()
    })
  }

  /** How many runtimes are not dead: what a shutdown question would be about. */
  liveCount(): number {
    return Object.values(this.store.snapshot().runtimes).filter(record => record.state !== 'dead').length
  }

  /**
   * Stop every runtime a session is bound to, one by one, through the same
   * serialized stop the panel uses: each binding is cleared, each runtime is
   * recorded dead, and no notice is queued. A shutdown that asks the person
   * first can therefore be recorded as a deliberate stop rather than left for
   * the next start's sweep to report as a crash.
   * @returns the runtimes that were stopped and the ones that failed.
   */
  async stopAllLive(): Promise<{ stopped: RuntimeId[], failed: { runtimeId: RuntimeId, message: string }[] }> {
    const registry = this.store.snapshot()
    const live = Object.values(registry.runtimes)
      .filter(record => record.state !== 'dead')
      .map(record => record.id)
    const stopped: RuntimeId[] = []
    const failed: { runtimeId: RuntimeId, message: string }[] = []
    for (const runtimeId of live) {
      try {
        await this.stop(runtimeId)
        stopped.push(runtimeId)
      } catch (error) {
        failed.push({ runtimeId, message: error instanceof Error ? error.message : String(error) })
      }
    }
    return { stopped, failed }
  }

  /** Run one cell under the session's selected runtime. */
  async execute(sessionId: string, code: string, signal: AbortSignal, showMaxBytes: number): Promise<CellResult> {
    if (signal.aborted) return { outputs: [], outcome: { kind: 'interrupted' } }
    const admitted = await this.admit(sessionId)
    if (admitted.kind === 'permission_changed') return { outputs: [], outcome: { kind: 'permission_changed', sandbox: admitted.sandbox } }
    if (admitted.kind !== 'ready') return { outputs: [], outcome: { kind: admitted.kind } }
    const { record, handle } = admitted
    try {
      await this.connect(handle)
    } catch (error) {
      if (this.isDeadConnect(error)) {
        await this.markDead(record.id)
        return { outputs: [], outcome: { kind: 'dead_not_executed' } }
      }
      return { outputs: [], outcome: { kind: 'runtime_unavailable' } }
    }
    const connection = handle.connection
    if (connection === undefined) return { outputs: [], outcome: { kind: 'runtime_unavailable' } }
    let status
    try {
      status = await connection.status()
    } catch (error) {
      this.dropConnection(handle)
      if (this.isDeadConnect(error)) {
        await this.markDead(record.id)
        return { outputs: [], outcome: { kind: 'dead_not_executed' } }
      }
      return { outputs: [], outcome: { kind: 'runtime_unavailable' } }
    }
    if (status.state === 'busy') {
      if (status.executionId !== null) {
        handle.inFlight = status.executionId
        handle.inFlightFromStatus = true
      }
      return { outputs: [], outcome: { kind: 'busy' } }
    }
    // Admission, connect and status all await: a cancel that landed meanwhile
    // must stop the code here, before it is sent, not interrupt it afterwards.
    // oxlint-disable-next-line typescript/no-unnecessary-condition -- the awaits above can flip it
    if (signal.aborted) return { outputs: [], outcome: { kind: 'interrupted' } }
    const executionId = newExecutionId(randomUUID())
    this.identities.set(sessionId, { runtimeId: record.id, executionId })
    handle.inFlight = executionId
    handle.inFlightFromStatus = false
    let completion
    try {
      const { services, sessionServices } = this.store.snapshot()
      const chosen = Object.hasOwn(sessionServices, sessionId) ? sessionServices[sessionId] : undefined
      completion = connection.execute(executionId, code, showMaxBytes, sessionId, allowedServices(record, chosen, services))
    } catch {
      handle.inFlight = undefined
      if (await this.confirmDead(record)) {
        await this.markDead(record.id)
        return { outputs: [], outcome: { kind: 'dead_during_execution' } }
      }
      this.dropConnection(handle)
      return { outputs: [], outcome: { kind: 'runtime_unavailable' } }
    }
    const aborted = new Promise<never>((_resolve, reject) => {
      if (signal.aborted) reject(new Error('aborted'))
      else signal.addEventListener('abort', () => { reject(new Error('aborted')) }, { once: true })
    })
    const settled = completion.then(
      (reply) => {
        handle.inFlight = undefined
        handle.inFlightFromStatus = false
        handle.settled = undefined
        return reply
      },
      (error: unknown) => {
        handle.inFlight = undefined
        handle.inFlightFromStatus = false
        handle.settled = undefined
        throw error
      },
    )
    handle.settled = settled
    settled.catch(() => {})
    try {
      const reply = await Promise.race([settled, aborted])
      if (reply.type === 'result' && reply.executionId === executionId) {
        this.emitJobsChanged() // the cell ended and may have started background jobs
        return reply.result
      }
      if (reply.type === 'error' && reply.code === 'BUSY') return { outputs: [], outcome: { kind: 'busy' } }
      // A protocol rejection (oversized frame, bad request) is not proof of
      // death: the process may be alive and answer the next call.
      this.dropConnection(handle)
      return { outputs: [], outcome: { kind: 'runtime_unavailable' } }
    } catch (error) {
      if (error instanceof Error && error.message === 'aborted') {
        try {
          await connection.interrupt(executionId)
        } catch {
          // The runtime may already have finished; the pending completion still clears.
        }
        // Give a cooperative runtime a brief chance to deliver its result so the
        // next call is not falsely busy; a GIL-bound one keeps the marker and
        // the next call returns busy immediately.
        await Promise.race([
          settled.then(() => true, () => true),
          new Promise<boolean>(resolve => setTimeout(() => { resolve(false) }, 100)),
        ])
        return { outputs: [], outcome: { kind: 'interrupted' } }
      }
      if (await this.confirmDead(record)) {
        await this.markDead(record.id)
        return { outputs: [], outcome: { kind: 'dead_during_execution' } }
      }
      this.dropConnection(handle)
      // The code was sent; it may or may not have run. Never claim it did not.
      return { outputs: [], outcome: { kind: 'result_unknown', runtimeId: record.id, executionId } }
    }
  }

  /** Identity of the last execution started for a session (ref verification). */
  lastExecution(sessionId: string): { runtimeId: RuntimeId, executionId: ExecutionId } | undefined {
    return this.identities.get(sessionId)
  }

  async list(): Promise<RuntimeSummary[]> {
    const registry = this.store.snapshot()
    const boundByRuntime = new Map<string, string>()
    for (const binding of Object.values(registry.bindings)) {
      if (binding.runtimeId !== null) boundByRuntime.set(binding.runtimeId, binding.sessionId)
    }
    const summaries: RuntimeSummary[] = []
    for (const record of Object.values(registry.runtimes)) {
      let availability: RuntimeSummary['availability'] = null
      const handle = this.handles.get(record.id)
      let activeExecutionId: ExecutionId | null = handle?.inFlight ?? null
      let jobs: JobSummary[] = []
      if (record.state !== 'dead') {
        try {
          await this.connect(this.handle(record))
          const status = await this.handle(record).connection?.status()
          if (status !== undefined) {
            availability = status.state
            activeExecutionId = handle?.inFlight ?? status.executionId
            jobs = status.jobs
          }
        } catch {
          availability = 'unreachable'
        }
      }
      summaries.push({
        id: record.id,
        cwd: record.cwd,
        sessionId: boundByRuntime.get(record.id) ?? null,
        state: record.state,
        availability,
        activeExecutionId,
        jobs,
        commandsLogPath: join(this.runtimeDir(record.id), 'commands.log'),
        staleServices: staleServices(record, registry.services),
        sandbox: record.sandbox,
        permissionChanged: this.permissionChanged(record, boundByRuntime.get(record.id)),
      })
    }
    return summaries
  }

  logs(query: LogQuery): Promise<LogPage> {
    if ('ref' in query) {
      const parsed = parseRef(query.ref)
      const matches = Object.values(this.store.snapshot().runtimes)
        .filter(record => runtimeShortId(record.id) === parsed.shortId)
      if (matches.length === 0) throw new ManagerError('BAD_REQUEST', 'no runtime matches this ref')
      if (matches.length > 1) throw new ManagerError('BAD_REQUEST', 'this ref matches more than one runtime')
      const match = matches[0]
      if (match === undefined) throw new ManagerError('BAD_REQUEST', 'no runtime matches this ref')
      return Promise.resolve(readRuntimeLogPage(this.runtimeDir(match.id), match.id, parsed.executionId, query.cursor))
    }
    const record = this.store.snapshot().runtimes[query.runtimeId]
    if (record === undefined) throw new ManagerError('BAD_REQUEST', 'runtime is not registered')
    if (query.source === 'launcher') return Promise.resolve(readLauncherLogPage(this.runtimeDir(record.id), record.id, query.cursor))
    return Promise.resolve(readRuntimeLogPage(this.runtimeDir(record.id), record.id, query.executionId, query.cursor))
  }

  pendingNotices(sessionId: string): Notice[] {
    return this.store.snapshot().bindings[sessionId]?.pending ?? []
  }

  async acknowledgeNotices(sessionId: string, ids: ReadonlySet<string>): Promise<void> {
    const binding = this.store.snapshot().bindings[sessionId]
    if (binding === undefined || binding.pending.length === 0) return
    if (!binding.pending.some(notice => ids.has(notice.id))) return
    await this.store.mutate(registry => {
      const current = registry.bindings[sessionId]
      if (current === undefined) return registry
      return {
        ...registry,
        bindings: {
          ...registry.bindings,
          [sessionId]: { ...current, pending: current.pending.filter(notice => !ids.has(notice.id)) },
        },
      }
    })
  }

  /** Whether the session has a binding record at all (records are never deleted). */
  hasBinding(sessionId: string): boolean {
    return this.store.snapshot().bindings[sessionId] !== undefined
  }

  boundRuntime(sessionId: string): RuntimeId | undefined {
    return this.store.snapshot().bindings[sessionId]?.runtimeId ?? undefined
  }

  /** The directory of the runtime this session is bound to; undefined when it has none. */
  runtimeDirOf(sessionId: string): string | undefined {
    const runtimeId = this.boundRuntime(sessionId)
    return runtimeId === undefined ? undefined : this.runtimeDir(runtimeId)
  }

  /** Append one line to the launcher log of the session's runtime, if it has one. */
  async noteLauncher(sessionId: string, line: string): Promise<void> {
    const runtimeId = this.boundRuntime(sessionId)
    if (runtimeId === undefined) return
    await new LauncherLog(this.runtimeDir(runtimeId)).append(runtimeId, `${line}\n`).catch(() => undefined)
  }

  /** One hourly pass over new/in-use records; serialized with create/select/stop. */
  sweepDeadRuntimes(): Promise<void> {
    return this.serialized(async () => {
      try {
        validateSocketRoot(this.socketRoot)
      } catch {
        return
      }
      for (const record of Object.values(this.store.snapshot().runtimes)) {
        if (this.disposed) return
        if (record.state === 'dead') {
          if (record.process !== null) await this.cleanupDead(record)
          continue
        }
        const handle = this.handle(record)
        const socketPresent = lookupSocket(this.socketPathFor(record.id))
        const identity = record.process === null
          ? ({ kind: 'failed', message: 'no recorded identity' } as const)
          : await this.identityLookup(record.process.pid)
        let dead = false
        if (record.process === null) dead = !socketPresent
        else if (identity.kind === 'gone') dead = true
        else if (identity.kind === 'found' && !sameIdentity(identity.identity, record.process)) dead = true
        if (!dead && !socketPresent) dead = true
        if (!dead && socketPresent) {
          try {
            await this.connect(handle)
            await handle.connection?.status()
          } catch (error) {
            if (this.isDeadConnect(error)) dead = true
          }
        }
        if (!dead) continue
        const session = Object.values(this.store.snapshot().bindings)
          .find(binding => binding.runtimeId === record.id)?.sessionId
        await this.markDeadUnlocked(record, session)
      }
    })
  }

  private serialized<T>(operation: () => Promise<T>): Promise<T> {
    const job = this.mutationTail.then(operation)
    this.mutationTail = job.then(() => undefined, () => undefined)
    return job
  }

  /**
   * Learn the session's directory before create/select use it. A live header or
   * a previous use answers at once; only a session nobody has opened since the
   * host started needs the stored header, and it is asked once.
   */
  private async prepareCwd(sessionId: string): Promise<void> {
    if (this.sessionCwds.has(sessionId)) return
    if (this.config.sessionCwd?.(sessionId) !== undefined) return
    const resolved = await this.config.sessionCwdResolve?.(sessionId)
    if (resolved !== undefined) this.sessionCwds.set(sessionId, managerCwd(resolved))
  }

  private cwdFor(sessionId: string, registry: Registry = this.store.snapshot()): string {
    const known = this.sessionCwds.get(sessionId)
    if (known !== undefined) return known
    const binding = registry.bindings[sessionId]
    if (binding !== undefined && binding.runtimeId !== null) {
      const bound = registry.runtimes[binding.runtimeId]
      if (bound !== undefined) return bound.cwd
    }
    const fromSession = this.config.sessionCwd?.(sessionId)
    if (fromSession !== undefined) {
      const real = managerCwd(fromSession)
      this.sessionCwds.set(sessionId, real)
      return real
    }
    throw new ManagerError('BAD_REQUEST', 'the session working directory is not available')
  }

  private runtimeDir(id: RuntimeId): string {
    return join(this.dshHome, RUNTIME_HOME, id)
  }

  private socketPathFor(id: RuntimeId): string {
    return socketPathFor(this.socketRoot, id)
  }

  private handle(record: RuntimeRecord): RuntimeHandle {
    let handle = this.handles.get(record.id)
    if (handle === undefined) {
      handle = {
        id: record.id,
        cwd: record.cwd,
        dir: this.runtimeDir(record.id),
        socketPath: this.socketPathFor(record.id),
        launcher: new LauncherLog(this.runtimeDir(record.id)),
      }
      this.handles.set(record.id, handle)
    }
    return handle
  }

  private dropConnection(handle: RuntimeHandle): void {
    handle.connection?.close()
    handle.connection = undefined
    handle.inFlight = undefined
  }

  private forget(handle: RuntimeHandle): void {
    this.dropConnection(handle)
    handle.process = undefined
  }

  private async connect(handle: RuntimeHandle): Promise<void> {
    if (handle.connection !== undefined && !handle.connection.closed) return
    if (handle.connection !== undefined) this.dropConnection(handle)
    if (handle.start !== undefined) {
      await handle.start
      return
    }
    const pending = RuntimeConnection.open(handle.socketPath, handle.id).then(connection => {
      handle.connection = connection
      connection.onLost(() => { void this.connectionLost(handle, connection).catch(() => undefined) })
      connection.onJobEnded((event) => { this.emitJobEnded(handle.id, [{ jobId: event.jobId, cause: event.cause }]) })
      // A failed call found the contract changed: look again, so the registry shows it.
      connection.onServiceStale((service) => { void this.scanService(service).catch(() => undefined) })
      connection.request({ type: 'status' }).then((reply) => {
        if (reply.type !== 'status') return
        if (reply.state === 'busy' && reply.executionId !== null) {
          handle.inFlight = reply.executionId
          handle.inFlightFromStatus = true
        }
        // Ends that happened while no host was connected (or before a host restart).
        this.emitJobEnded(handle.id, reply.ended)
      }, () => {}).catch(() => {})
    }).finally(() => { handle.start = undefined })
    handle.start = pending
    await pending
  }

  private isDeadConnect(error: unknown): boolean {
    const code = errnoOf(error)
    return code === 'ENOENT' || code === 'ECONNREFUSED'
  }

  /** Only proven absence counts as death; protocol/transport noise does not. */
  private async confirmDead(record: RuntimeRecord): Promise<boolean> {
    if (this.disposed) return false
    if (!existsSync(this.socketPathFor(record.id))) return true
    if (record.process === null) return false
    const lookup = await this.identityLookup(record.process.pid)
    if (lookup.kind === 'gone') return true
    if (lookup.kind === 'found' && !sameIdentity(lookup.identity, record.process)) return true
    return false
  }

  private notice(reason: Notice['reason'], previous: RuntimeId | null, current: RuntimeId | null, variables: Notice['variables']): Notice {
    return { v: 2, id: newNoticeId(randomUUID()), reason, previous, current, variables }
  }

  /** The session's sandbox mode changed (R6a): clients list again to see `permissionChanged`. Nothing is stored. */
  sessionModeChanged(sessionId: string): void {
    this.emitRuntimesChanged()
    this.emitSelectionChanged(sessionId)
  }

  /**
   * Tell every watcher of this session what its selection became; an unchanged
   * value is not a change and sends nothing (R7).
   */
  private emitSelectionChanged(sessionId: string): void {
    const current = this.selectionOf(sessionId)
    if (this.emittedSelections.get(sessionId) === current) return
    this.emittedSelections.set(sessionId, current)
    for (const listener of this.selectionListeners) listener(sessionId, current)
  }

  /** Not a selection change: no session's selection or options differ, so nothing locks. */
  private emitJobsChanged(): void {
    for (const listener of this.jobsListeners) listener()
  }

  private emitRuntimesChanged(): void {
    for (const listener of this.runtimesListeners) listener()
  }

  /**
   * The runtime side dropped a live connection: confirm death (socket gone or
   * process gone/reused) and clear the selection. The process may not be reaped
   * yet when the socket closes, so the check is retried a few times; an
   * unconfirmed loss only drops the connection (next use reconnects).
   */
  private async connectionLost(handle: RuntimeHandle, connection: RuntimeConnection): Promise<void> {
    for (let attempt = 0; attempt < LOST_CHECKS; attempt += 1) {
      if (attempt > 0) await new Promise(resolve => setTimeout(resolve, LOST_CHECK_GAP_MS).unref())
      const settled = await this.serialized(async () => {
        if (this.disposed || handle.connection !== connection) return true
        const record = this.store.snapshot().runtimes[handle.id]
        if (record === undefined || record.state === 'dead') return true
        if (!(await this.confirmDead(record))) return false
        await this.markDeadUnlocked(record)
        return true
      })
      if (settled) return
    }
    if (handle.connection === connection) this.dropConnection(handle)
    // Alive but disconnected: reconnect so job ends keep arriving without an execute.
    for (let attempt = 0; attempt < RECONNECT_TRIES && !this.disposed; attempt += 1) {
      await new Promise(resolve => setTimeout(resolve, RECONNECT_GAP_MS).unref())
      const record = this.store.snapshot().runtimes[handle.id]
      if (record === undefined || record.state === 'dead' || handle.connection !== undefined) return
      try {
        await this.connect(handle)
        return
      } catch {
        // try again
      }
    }
  }

  /** R3: the bound session's current mode when it differs from the runtime's; computed, never stored. */
  private permissionChanged(record: RuntimeRecord, sessionId: string | undefined): SessionSandboxMode | null {
    if (record.state !== 'in-use' || sessionId === undefined) return null
    const mode = this.config.sessionMode(sessionId)
    return mode !== undefined && mode !== record.sandbox ? mode : null
  }

  private async admit(sessionId: string): Promise<Admission> {
    return this.serialized(async (): Promise<Admission> => {
      const registry = this.store.snapshot()
      const binding = registry.bindings[sessionId]
      if (binding === undefined || binding.runtimeId === null) return { kind: 'no_selection' }
      const record = registry.runtimes[binding.runtimeId]
      if (record === undefined || record.state !== 'in-use') return { kind: 'dead_not_executed' }
      // R6: a runtime started under another mode than the session's current one runs nothing.
      const mode = this.config.sessionMode(sessionId)
      if (mode !== undefined && mode !== record.sandbox) return { kind: 'permission_changed', sandbox: record.sandbox }
      const handle = this.handle(record)
      // An in-flight execution this host started is busy immediately. One learned
      // from a status probe after a host restart has no completion promise, so it
      // must be re-probed once: a finished old execution would otherwise keep the
      // selection busy forever.
      if (handle.inFlight !== undefined) {
        if (handle.inFlightFromStatus !== true) return { kind: 'busy' }
        try {
          await this.connect(handle)
          const status = await handle.connection?.status()
          if (status?.state !== 'idle') return { kind: 'busy' }
          handle.inFlight = undefined
          handle.inFlightFromStatus = false
        } catch {
          return { kind: 'busy' }
        }
      }
      return { kind: 'ready', record, handle }
    })
  }

  private async ensureSourceIdle(record: RuntimeRecord): Promise<void> {
    const handle = this.handle(record)
    if (handle.inFlight !== undefined && handle.inFlightFromStatus !== true) {
      throw new ManagerError('BUSY', 'current runtime is still running code')
    }
    try {
      await this.connect(handle)
      const status = await handle.connection?.status()
      if (status?.state === 'busy') throw new ManagerError('BUSY', 'current runtime is still running code')
      handle.inFlight = undefined
      handle.inFlightFromStatus = false
    } catch (error) {
      if (error instanceof ManagerError) throw error
      throw new ManagerError('UNREACHABLE', 'current runtime cannot be confirmed; handle it outside the panel')
    }
  }

  /** Stop one live process after confirming its recorded identity. */
  private async stopRecord(record: RuntimeRecord): Promise<void> {
    if (record.process === null) throw new ManagerError('UNREACHABLE', 'runtime identity is unknown; handle it outside the panel')
    const identity = record.process
    const before = await this.identityLookup(identity.pid)
    if (before.kind === 'gone') {
      this.cleanupSocket(record.id)
      return
    }
    if (before.kind === 'failed') throw new ManagerError('UNREACHABLE', 'runtime identity cannot be queried; handle it outside the panel')
    if (!sameIdentity(before.identity, identity)) {
      this.cleanupSocket(record.id)
      return
    }
    const handle = this.handle(record)
    let processGroupId: number
    try {
      await this.connect(handle)
      const status = await handle.connection?.status()
      if (status === undefined) throw new Error('no status')
      processGroupId = status.processGroupId
    } catch {
      throw new ManagerError('UNREACHABLE', 'runtime identity cannot be confirmed; handle it outside the panel')
    }
    // SIGTERM first: the runtime then kills its sh commands, which run in their
    // own process groups and would outlive a group SIGKILL. The group SIGKILL
    // still follows for everything else the runtime started.
    try {
      process.kill(identity.pid, 'SIGTERM')
    } catch {
      // Already gone; the confirmation below decides.
    }
    const termDeadline = Date.now() + STOP_TERM_MS
    while (Date.now() < termDeadline && (await this.identityLookup(identity.pid)).kind === 'found') {
      await new Promise(resolve => setTimeout(resolve, 25))
    }
    try {
      process.kill(-processGroupId, 'SIGKILL')
    } catch {
      // Already gone; the confirmation below decides.
    }
    const deadline = Date.now() + STOP_CONFIRM_MS
    for (;;) {
      const after = await this.identityLookup(identity.pid)
      if (after.kind === 'gone') break
      if (after.kind === 'found' && !sameIdentity(after.identity, identity)) break
      if (Date.now() > deadline) throw new ManagerError('UNREACHABLE', 'runtime did not stop within the confirmation window; handle it outside the panel')
      await new Promise(resolve => setTimeout(resolve, 25))
    }
    this.forget(handle)
    this.cleanupSocket(record.id)
  }

  private cleanupSocket(id: RuntimeId): void {
    const path = this.socketPathFor(id)
    try {
      const info = lstatSync(path)
      if (info.isSocket() && !info.isSymbolicLink()) unlinkSync(path)
    } catch {
      // Nothing to clean.
    }
  }

  private discardHandle(handle: RuntimeHandle): void {
    const pid = handle.process?.pid
    if (pid !== undefined) {
      try {
        process.kill(-pid, 'SIGKILL')
      } catch {
        // Already gone.
      }
    }
    this.forget(handle)
    this.cleanupSocket(handle.id)
  }

  /** Mark one runtime dead, clear its binding and queue a crashed notice. */
  private markDead(runtimeId: RuntimeId, knownSession?: string): Promise<void> {
    return this.serialized(async () => {
      const record = this.store.snapshot().runtimes[runtimeId]
      if (record === undefined) return
      await this.markDeadUnlocked(record, knownSession)
    })
  }

  private async markDeadUnlocked(record: RuntimeRecord, knownSession?: string): Promise<void> {
    if (this.disposed) return
    if (record.state === 'dead' && record.process === null) return
    const session = knownSession ?? Object.values(this.store.snapshot().bindings)
      .find(binding => binding.runtimeId === record.id)?.sessionId
    await this.store.mutate(state => {
      const current = state.runtimes[record.id]
      if (current === undefined) return state
      const runtimes = { ...state.runtimes, [record.id]: { ...current, state: 'dead' } as RuntimeRecord }
      const bindings = { ...state.bindings }
      if (session !== undefined) {
        const binding = bindings[session]
        if (binding !== undefined) {
          bindings[session] = {
            ...binding,
            runtimeId: null,
            // R7: a failure reports the failure. It declares no variable state
            // (null); the reminder belongs to the next successful rebind.
            pending: [...binding.pending, this.notice('crashed', record.id, null, null)],
          }
        }
      }
      return { ...state, runtimes, bindings }
    })
    if (session !== undefined) this.emitSelectionChanged(session)
    this.emitRuntimesChanged()
    const handle = this.handles.get(record.id)
    if (handle !== undefined) this.forget(handle)
    await this.cleanupDead(record)
  }

  /** Best-effort process/socket cleanup for a dead record; keeps identity on failure. */
  private async cleanupDead(record: RuntimeRecord): Promise<void> {
    if (record.process !== null) {
      const killed = await killConfirmedGroup(this.config.python, this.config.identityScriptPath, record.process)
      if (killed) {
        await this.store.mutate(state => ({
          ...state,
          runtimes: { ...state.runtimes, [record.id]: { ...state.runtimes[record.id], process: null } as RuntimeRecord },
        })).catch(() => undefined)
      }
    }
    this.cleanupSocket(record.id)
  }

  private async startRuntime(handle: RuntimeHandle): Promise<void> {
    await mkdir(handle.dir, { recursive: true, mode: 0o700 })
    const realDir = realpathSync(handle.dir)
    // Without the relay the runtime could reach no service; its error carries the owner's fix.
    await this.ensureRelay()
    // Inject every service that scans now; the runtime keeps this set for its lifetime.
    const injected: { name: string, registrationId: ServiceRecord['registrationId'], relay: string, digest: string, path: string }[] = []
    for (const service of await this.scanAll()) {
      if (service.scan?.ok !== true) continue
      const path = join(this.serviceRoot(), service.name, `${service.scan.digest}-g${String(SERVICE_GENERATOR_VERSION)}`)
      injected.push({ name: service.name, registrationId: service.registrationId, relay: this.relay.socketPath, digest: service.scan.digest, path })
    }
    const manifests = join(this.serviceRoot(), 'manifests')
    await mkdir(manifests, { recursive: true, mode: 0o700 })
    const manifest = join(manifests, `${handle.id}.json`)
    // No address: the runtime reaches every service through the relay by its own id, the name and the registration.
    await writeFile(manifest, `${JSON.stringify({ v: 2, runtimeId: handle.id, services: injected })}\n`, { mode: 0o600 })
    await this.store.mutate(registry => ({
      ...registry,
      runtimes: {
        ...registry.runtimes,
        [handle.id]: {
          ...registry.runtimes[handle.id],
          services: Object.fromEntries(injected.map(item => [item.name, { registrationId: item.registrationId, digest: item.digest }])),
        } as RuntimeRecord,
      },
    }))
    const argv = [
      this.config.python, '-I', '-u', this.config.scriptPath,
      '--runtime-id', handle.id,
      '--socket', handle.socketPath,
      '--log-dir', handle.dir,
      '--services', manifest,
    ]
    // R1: danger-full-access starts the runtime without a write rule, as DSH's own bash does.
    let launch = argv
    if (this.store.snapshot().runtimes[handle.id]?.sandbox !== 'danger-full-access') {
      const writable = [realDir, this.socketRoot]
      const worktree = await worktreeGitRoots(handle.cwd, [handle.cwd, ...writable, '/tmp', tmpdir()])
      const confined = await this.sandbox.confine(argv, {
        mode: 'workspace-write',
        workspaceRoot: handle.cwd,
        additionalWritableRoots: [...writable, ...worktree],
      })
      if (confined.enforcement !== 'full') throw new ManagerError('BAD_REQUEST', 'sandbox enforcement is partial; refusing to start the runtime')
      launch = confined.argv
    }
    const [program, ...programArgs] = launch
    if (program === undefined) throw new ManagerError('BAD_REQUEST', 'sandbox returned an empty argv')
    // DSH's own scrub: no KEY/PASSWORD/SECRET/TOKEN or DSH_* names; then the
    // plugin's tool directory first on PATH (invariant 2).
    const env = scrubbedParentEnv()
    try {
      const bin = await prepareToolPath(join(this.dshHome, RUNTIME_HOME, TOOL_BIN))
      env.PATH = env.PATH === undefined || env.PATH === '' ? bin : `${bin}:${env.PATH}`
    } catch (error) {
      await handle.launcher.append(handle.id, `rg is not available to the runtime: ${error instanceof Error ? error.message : String(error)}\n`)
    }
    const child = spawn(program, programArgs, {
      cwd: handle.cwd,
      env,
      detached: true,
      stdio: ['ignore', 'ignore', 'pipe'],
    })
    handle.process = child
    child.on('error', (error: Error) => {
      handle.spawnError = error
      void handle.launcher.append(handle.id, `failed to start the runtime: ${error.message}\n`)
      this.forget(handle)
    })
    child.on('exit', (code, signal) => {
      void handle.launcher.append(handle.id, `runtime process exited (code ${String(code)}, signal ${String(signal)})\n`)
      // Let the peer's socket close drive connectionLost. Closing it locally here
      // can suppress that notification when the child exit arrives first.
      if (handle.process === child) handle.process = undefined
    })
    child.stderr.setEncoding('utf8')
    child.stderr.on('data', (chunk: string) => { void handle.launcher.append(handle.id, chunk) })
    child.unref()
  }

  private async waitReady(handle: RuntimeHandle): Promise<void> {
    const child = handle.process
    if (child === undefined) throw new ManagerError('UNREACHABLE', 'runtime process was not started')
    const deadline = Date.now() + STARTUP_DEADLINE_MS
    for (;;) {
      if (handle.spawnError !== undefined) throw new ManagerError('UNREACHABLE', `runtime process could not start: ${handle.spawnError.message}`)
      if (child.exitCode !== null || child.signalCode !== null) throw new ManagerError('UNREACHABLE', 'runtime process exited before it answered')
      try {
        await this.connect(handle)
        child.stderr?.destroy()
        return
      } catch (error) {
        if (!this.isDeadConnect(error) && !(error instanceof TimeoutError)) throw error
        if (Date.now() > deadline) throw new ManagerError('UNREACHABLE', 'runtime did not become reachable before the startup deadline')
        await new Promise(resolve => setTimeout(resolve, 50))
      }
    }
  }

  private async identityOf(handle: RuntimeHandle): Promise<ProcessIdentity> {
    const pid = handle.process?.pid
    if (pid === undefined) throw new ManagerError('UNREACHABLE', 'runtime process has no pid')
    const lookup = await this.identityLookup(pid)
    if (lookup.kind === 'gone') throw new ManagerError('UNREACHABLE', 'runtime process disappeared during startup')
    if (lookup.kind === 'failed') throw new ManagerError('UNREACHABLE', `runtime identity cannot be queried: ${lookup.message}`)
    return lookup.identity
  }

  private identityLookup(pid: number): Promise<IdentityLookup> {
    return this.config.identityLookup === undefined
      ? queryIdentity(this.config.python, this.config.identityScriptPath, pid)
      : this.config.identityLookup(pid)
  }
}

/** Realpath of the session cwd; it must already be absolute. */
export function managerCwd(cwd: string): string {
  if (!isAbsolute(cwd)) throw new ManagerError('BAD_REQUEST', 'runtime working directory must be absolute')
  return realpathOrAbsolute(cwd)
}
