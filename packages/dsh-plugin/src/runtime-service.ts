/**
 * Global host plugin: opens the runtime registry, starts the detached runtime
 * processes, exposes `ctx.wattCodeRuntime`, registers the `wattCodeRuntime.manage`
 * Remote endpoint, and publishes selection invalidations.
 */

import { Service } from '@deepseek-ai/cordis'
import { Remote, TypertRemoteService } from '@deepseek-ai/dsh-typert-protocol'
import type { Context } from '@deepseek-ai/cordis'
import { fileURLToPath } from 'node:url'
import type {
  OutputLimits,
  CellResult,
  JobsChanged,
  SelectionChanged,
  ExecutionId,
  JobSummary,
  LogPage,
  LogQuery,
  ManagementReply,
  ManagementRequest,
  Notice,
  RuntimeId,
  RuntimeSummary,
} from './runtime-protocol.js'
import { ProtocolError, parseManagementRequest } from './runtime-protocol.js'
import type { HostServiceOffer } from './host-services.js'
import { RegistryStore, type StorageDomainLike } from './runtime-registry.js'
import { OutputLimitsStore } from './output-limits.js'
import type { SwapSettingsRead } from './swap-settings.js'
import { SwapSettingsStore } from './swap-settings.js'
import type { SessionEventLike } from './swap-ledger.js'
import { foldLedger } from './swap-ledger.js'
import { syncSwappedOut } from './swapped-out.js'
import type { SlotSessionLike } from './prompt-slots.js'
import { PromptSlots } from './prompt-slots.js'
import type { SlotInput } from './prompt-slots-protocol.js'
import { PROMPT_SLOTS_EVENT, parseSlotInputs } from './prompt-slots-protocol.js'
import { checkSequence, sequenceMessage } from './prompt-sequence.js'
import { ServiceSections } from './service-sections.js'
import { SERVICE_SECTIONS_EVENT } from './service-sections-protocol.js'
import type { CredentialsLike, SandboxLike, SandboxPolicyLike } from './runtime-manager.js'
import { ManagerError, RuntimeManager, resolveDshHome } from './runtime-manager.js'
import { assertNotOldHome } from './home-guard.js'
import {
  WATT_CODE_REMOTE_METHOD,
  WATT_CODE_REMOTE_NAMESPACE,
  WATT_CODE_REMOTE_SERVICE,
  hostContribution,
} from './remote-descriptor.js'
import { jobsDescriptor, runtimesDescriptor, selectionDescriptor } from './selection-descriptor.js'
import { jobsStream, runtimesStream, selectionStream } from './selection-stream.js'
import type { RuntimesChanged, SessionEntry } from './runtime-protocol.js'
import { buildSessionEntries, orderSessions, type SessionRowLike, type WorkspaceLike } from './session-list.js'
import { createGrouper } from './session-group.js'
import type { DeliveryAgentLike } from './job-delivery.js'
import { JobNoticeDelivery } from './job-delivery.js'
import type { NoticeMessageLike } from './job-notice.js'

export interface Config {
  /** Absolute path of the runtime's dedicated Python; deploy.sh installs it and writes it here. */
  python: string
  /** Absolute path of the old DSH home; loading from it (or an alias) is refused. */
  oldHome: string
}

export const inject = ['storageDomain', 'sandbox', 'typert', 'sessions', 'credentials']

declare module '@deepseek-ai/dsh-typert-protocol' {
  interface TypertRegistryContract {
    register(contribution: unknown): unknown
  }
}

declare module '@deepseek-ai/cordis' {
  interface Context {
    storageDomain: StorageDomainLike
    sandbox: SandboxLike
    credentials: CredentialsLike
    sessions: SessionLookup
    wattCodeRuntime: RuntimeService
  }
}

interface SessionLookup {
  get(id: string): { readonly header: { readonly id: string, readonly cwd?: string }, snapshotEvents(): readonly SessionEventLike[] } | undefined
}

/** DSH's session controller: resumes a session that is not live, and lists the visible ones. */
interface SessionControllerLike {
  resolveAgent(sessionId: string): Promise<{ readonly agent: { readonly session: SlotSessionLike } & DeliveryAgentLike } | { readonly error: unknown }>
  /** Every visible session row, cold sessions included (T2). */
  list(request: { cursor?: string }, signal: AbortSignal): Promise<{ readonly items: readonly SessionRowLike[] }>
}

/** DSH's stored session headers: the directory of a session nobody has opened yet. */
interface SessionPersistenceLike {
  list(options?: { signal?: AbortSignal }): Promise<readonly { readonly header: { readonly id: string, readonly cwd?: string } }[]>
  /** A read handle on one stored session: what it last recorded, without opening an agent. */
  open(id: string, access: 'read'): Promise<{
    read(): Promise<{ readonly events: readonly { readonly type?: string, readonly data?: { readonly mode?: string } }[] }>
    close(): Promise<void>
  }>
}

/** DSH's workspaces and its archive: grouping fallback and the archived sessions to leave out. */
interface WorkspaceRegistryLike {
  list(): readonly WorkspaceLike[]
  readonly archivedSessionIds: readonly string[]
}

/** The DSH services the host reads by name (not injected: the host must not reload with them). */
interface HostLookups {
  get(name: 'agents'): { get(sessionId: string): DeliveryAgentLike | undefined } | undefined
  get(name: 'sessionController'): SessionControllerLike | undefined
  get(name: 'sessionPersistence'): SessionPersistenceLike | undefined
  get(name: 'workspaceRegistry'): WorkspaceRegistryLike | undefined
  get(name: 'sandboxPolicy'): SandboxPolicyLike | undefined
  inject(deps: string[], callback: (ctx: HostLookups & HostEvents) => void): unknown
}

interface HostEvents {
  on(event: 'agent/status', listener: (payload: { agent: DeliveryAgentLike, status: 'idle' | 'running' }) => void): unknown
  on(event: 'session/event', listener: (session: { readonly header: { readonly id: string } }, event: { readonly type: string }) => void): unknown
  effect(callback: () => () => void, label: string): unknown
}

export interface WattCodePresetDefinition {
  /** DSH preset id; validated by DSH. */
  id: string
  /** Display name; validated by DSH. */
  name: string
  /** Initial slots for new sessions (system-prompt-slots R7). */
  slots: SlotInput[]
  /** Passed to DSH as is. */
  description?: string
  order?: number
}

/** The Watt Code preset plugin's entry, next to this package (as server.py is). */
const PRESET_PLUGIN = fileURLToPath(new URL('../../dsh-preset-plugin/index.js', import.meta.url))

/** DSH's agent preset registry, as far as registerPreset uses it. */
interface AgentPresetsLike {
  register(definition: {
    id: string
    name: string
    description?: string
    order?: number
    plugins: { id: string, name: string, config: { oldHome: string, slots: SlotInput[] } }[]
  }): Promise<() => Promise<void>>
  list(): Promise<readonly { readonly id: string, readonly broken?: string }[]>
}

/** Cordis service facade over the manager (the preset plugin injects it). */
export class RuntimeService extends Service {
  /** sessionId -> in-flight auto-prepare; removed when it settles. */
  private readonly autoPending = new Map<string, Promise<void>>()
  /** Presets this host registered: id -> the unregister of the live registration. */
  private readonly registered = new Map<string, () => Promise<void>>()
  /** Per preset id: the tail of its registrations and unregistrations, run in call order. */
  private readonly presetQueues = new Map<string, Promise<unknown>>()

  constructor(
    ctx: Context,
    private readonly manager: RuntimeManager,
    private readonly limits: OutputLimitsStore,
    private readonly swap: SwapSettingsStore,
    private readonly slots: PromptSlots,
    private readonly sections: ServiceSections,
    private readonly delivery: JobNoticeDelivery,
    private readonly oldHome: string,
  ) {
    super(ctx, 'wattCodeRuntime')
  }

  /**
   * Register a preset whose only plugin is Watt Code (R1). The same id again,
   * registered through here, replaces the earlier one (R3).
   * Use as ctx.effect(() => ctx.wattCodeRuntime.registerPreset(def)).
   */
  async registerPreset(definition: WattCodePresetDefinition): Promise<() => Promise<void>> {
    const { id, name, description, order } = definition
    if (typeof id !== 'string' || id === '') throw new Error('watt-code: preset id must be a non-empty string')
    if (typeof name !== 'string' || name === '') throw new Error('watt-code: preset name must be a non-empty string')
    const slots = parseSlotInputs(definition.slots)
    // Every slot carries its own order; a preset that leaves one out, or uses one twice, is not registered.
    const problem = checkSequence(slots.map(slot => slot.kind === 'text' ? slot : { ...slot, sha256: '', bytes: 0 }), [])
    if (problem !== null) throw new Error(`watt-code: preset slots: ${sequenceMessage(problem)}`)
    return this.inPresetQueue(id, async () => {
      const previous = this.registered.get(id)
      if (previous !== undefined) {
        this.registered.delete(id)
        await previous()
      }
      const registry = this.ctx.get('agentPresets') as AgentPresetsLike | undefined
      if (registry === undefined) throw new Error('watt-code: agentPresets is not available; inject it in the calling plugin')
      const unregister = await registry.register({
        id,
        name,
        ...description === undefined ? {} : { description },
        ...order === undefined ? {} : { order },
        plugins: [{ id: 'watt-code-plugin', name: PRESET_PLUGIN, config: { oldHome: this.oldHome, slots } }],
      })
      // A preset DSH could not load is not kept: it would hold the id with nothing behind it.
      const broken = (await registry.list()).find(row => row.id === id)?.broken
      if (broken !== undefined) {
        await unregister()
        throw new Error(broken)
      }
      this.registered.set(id, unregister)
      // Only this registration: once a later one replaced it, this does nothing.
      return () => this.inPresetQueue(id, async () => {
        if (this.registered.get(id) !== unregister) return
        this.registered.delete(id)
        await unregister()
      })
    })
  }

  /** Run a registration step for the id after every earlier one for that id has settled. */
  private inPresetQueue<T>(id: string, step: () => Promise<T>): Promise<T> {
    const run = (this.presetQueues.get(id) ?? Promise.resolve()).catch(() => undefined).then(step)
    const tail = run.catch(() => undefined)
    this.presetQueues.set(id, tail)
    void tail.then(() => { if (this.presetQueues.get(id) === tail) this.presetQueues.delete(id) })
    return run
  }

  /** Offer a host service for the plugin's lifetime: ctx.effect(() => ctx.wattCodeRuntime.registerHostService(offer)). */
  registerHostService(offer: HostServiceOffer): () => void {
    return this.manager.offers.offer(offer)
  }

  /** The text after the fixed system prompt for this step of the session (system prompt slots). */
  slotsForStep(session: SlotSessionLike): string {
    return this.slots.slotsForStep(session)
  }

  /** Give a new session its own copy of the registered services' instructions (service-instructions-prompt R7). */
  copyServiceSections(session: SlotSessionLike): void {
    this.sections.copyForNewSession(session)
  }

  /** Apply the preset's initial slots to a session that has never sent a request. */
  autoApplySlots(session: SlotSessionLike, slots: SlotInput[]): void {
    this.slots.autoApply(session, slots)
  }

  /** The swap-out settings as stored now; a damaged record yields the defaults and the reason. */
  swapSettings(): SwapSettingsRead {
    return this.swap.read()
  }

  execute(sessionId: string, code: string, signal: AbortSignal, showMaxBytes: number): Promise<CellResult> {
    return this.manager.execute(sessionId, code, signal, showMaxBytes)
  }

  /**
   * The limits for one execute_code, read once at its start. A damaged stored
   * record yields the defaults and one line in the runtime's launcher log.
   */
  async outputLimits(sessionId: string): Promise<OutputLimits> {
    const read = this.limits.read()
    if (read.error !== null) await this.manager.noteLauncher(sessionId, read.error)
    return read.limits
  }

  ensureSession(sessionId: string, cwd: string): void {
    this.manager.ensureSession(sessionId, cwd)
  }

  create(sessionId: string): Promise<RuntimeSummary> {
    return this.manager.create(sessionId)
  }

  select(sessionId: string, runtimeId: RuntimeId, expectedCurrent: RuntimeId | null, discardConfirmed: boolean): Promise<void> {
    return this.manager.select(sessionId, runtimeId, expectedCurrent, discardConfirmed)
  }

  stop(runtimeId: RuntimeId): Promise<void> {
    return this.manager.stop(runtimeId)
  }

  /**
   * Stop every bound runtime now, recorded as a deliberate stop (the wrapper
   * asks the person first and then sends SIGUSR2). A shutdown that answers yes
   * therefore leaves no crash notice behind; the next start sees `dead`
   * runtimes with no bindings.
   */
  /**
   * Ask whether this shutdown should stop the runtimes too, and stop them when
   * the answer is yes. Only a person at a terminal can answer, so anything else
   * (no terminal, EOF) keeps them - the safe default, since a runtime holds the
   * session's variables. The disposer awaits this, so DSH exits only afterwards.
   */
  async askAndStopForShutdown(): Promise<void> {
    const live = this.manager.liveCount()
    if (live === 0 || !process.stdin.isTTY) return
    const { createInterface } = await import('node:readline/promises')
    const terminal = createInterface({ input: process.stdin, output: process.stderr })
    let answer = ''
    try {
      // An input that ends closes readline without settling question(): race it
      // against the close so an EOF answers "no" instead of hanging the shutdown.
      const closed = new Promise<string>(resolve => {
        terminal.once('close', () => { resolve('') })
        process.stdin.once('end', () => { resolve('') })
      })
      answer = await Promise.race([
        terminal.question(
          `watt-code: ${String(live)} runtime(s) are still running; stopping them loses their variables (code files are not affected). Stop them too? [y/N] `,
        ),
        closed,
      ])
    } catch {
      answer = ''
    } finally {
      terminal.close()
    }
    if (!['y', 'yes'].includes(answer.trim().toLowerCase())) {
      console.error('watt-code: runtimes stay up; the next start reuses them')
      return
    }
    const { stopped, failed } = await this.manager.stopAllLive()
    for (const one of failed) console.error(`watt-code: stopping ${one.runtimeId} failed: ${one.message}`)
    const tail = failed.length === 0 ? '' : `, ${String(failed.length)} failed`
    console.error(`watt-code: stopped ${String(stopped.length)} runtime(s) for this shutdown${tail}`)
  }

  /** Called by the preset when a new session qualifies. No-op if one is already in flight. Failures are swallowed. */
  autoPrepare(sessionId: string, cwd: string): void {
    if (this.autoPending.has(sessionId)) return
    // Deferred one microtask, so a synchronous failure still settles after the entry is stored.
    const run = Promise.resolve().then(async () => {
      try {
        this.ensureSession(sessionId, cwd)
        const id = (await this.create(sessionId)).id
        // Expecting no current selection: never overrides one the user made meanwhile.
        await this.select(sessionId, id, null, false)
      } catch {
        // No retry, no notice, no cleanup: the session stays without a runtime,
        // or the created one stays new for the user to use or stop.
      } finally {
        this.autoPending.delete(sessionId)
      }
    })
    this.autoPending.set(sessionId, run)
  }

  /** pre-step: wait for an in-flight auto-prepare (not cancellable; bounded by create's startup deadline). */
  awaitAutoPrepare(sessionId: string): Promise<void> {
    return this.autoPending.get(sessionId) ?? Promise.resolve()
  }

  /** Whether the registry has a binding record; boundRuntime() cannot tell "no record" from "runtimeId null". */
  hasBinding(sessionId: string): boolean {
    return this.manager.hasBinding(sessionId)
  }

  lastExecution(sessionId: string): { runtimeId: RuntimeId, executionId: ExecutionId } | undefined {
    return this.manager.lastExecution(sessionId)
  }

  list(): Promise<RuntimeSummary[]> {
    return this.manager.list()
  }

  logs(query: LogQuery): Promise<LogPage> {
    return this.manager.logs(query)
  }

  pendingNotices(sessionId: string): Notice[] {
    return this.manager.pendingNotices(sessionId)
  }

  acknowledgeNotices(sessionId: string, ids: ReadonlySet<string>): Promise<void> {
    return this.manager.acknowledgeNotices(sessionId, ids)
  }

  boundRuntime(sessionId: string): RuntimeId | undefined {
    return this.manager.boundRuntime(sessionId)
  }

  /** Bring the session's swapped-out file up to date; a failure goes to the launcher log, never to the caller. */
  async syncSwappedOut(sessionId: string, events: readonly SessionEventLike[]): Promise<void> {
    const dir = this.manager.runtimeDirOf(sessionId)
    if (dir === undefined) return
    const failure = await syncSwappedOut(events, dir)
    if (failure !== null) await this.manager.noteLauncher(sessionId, failure)
  }

  /** Notices this host queued for the session that are not in its log yet; pre-step re-adds them after a cancel. */
  queuedJobNotices(sessionId: string): NoticeMessageLike[] {
    return this.delivery.queued(sessionId)
  }

  runningJobs(sessionId: string): Promise<JobSummary[] | undefined> {
    return this.manager.runningJobs(sessionId)
  }
}

/** Remote endpoint: one strict `manage` command plus the selection and jobs streams. */
class RuntimeRemote extends TypertRemoteService {
  constructor(
    ctx: Context,
    private readonly runtime: RuntimeManager,
    private readonly sessions: SessionLookup,
    private readonly limits: OutputLimitsStore,
    private readonly swap: SwapSettingsStore,
    private readonly slots: PromptSlots,
    private readonly sections: ServiceSections,
    /**
     * The facade the browser must not bypass: create and select keep their
     * session-directory and notice behaviour there, so the panel and the host's
     * own callers run the same code (runtime-quick-bind T6).
     */
    private readonly facade: RuntimeService,
  ) {
    super(ctx, WATT_CODE_REMOTE_SERVICE, { namespace: WATT_CODE_REMOTE_NAMESPACE })
  }

  /**
   * The recovery list's data (R1–R3): DSH's visible sessions, each with its
   * group and its current selection. Read-only; it creates and selects nothing.
   * Every session of this profile is a Watt Code session (invariant 7).
   */
  private async sessionEntries(currentSessionId: string): Promise<SessionEntry[]> {
    const lookups = this.ctx as unknown as HostLookups
    const controller = lookups.get('sessionController')
    // Not an empty list: "no sessions" and "cannot ask" must not look alike, or
    // the panel would mark every row as unbound-in-elsewhere and lose the retry.
    if (controller === undefined) throw new ManagerError('BAD_REQUEST', 'the session list is not available')
    const signal = new AbortController().signal
    const rows = (await controller.list({}, signal)).items
    const registry = lookups.get('workspaceRegistry')
    const entries = await buildSessionEntries({
      rows,
      archived: registry?.archivedSessionIds ?? [],
      workspaces: registry?.list() ?? [],
      selectionOf: sessionId => this.runtime.selectionOf(sessionId),
      groupOf: this.groupOf,
    })
    return orderSessions(entries, currentSessionId, Date.now())
  }

  /** One `git rev-parse` per directory for this host's lifetime. */
  private readonly groupOf = createGrouper()



  /** A live session, or one resumed through the session controller; undefined when unknown. */
  private async session(sessionId: string): Promise<SlotSessionLike | undefined> {
    const live = this.sessions.get(sessionId)
    if (live !== undefined) return live
    const controller = (this.ctx as unknown as { get(name: 'sessionController'): SessionControllerLike | undefined }).get('sessionController')
    const resolved = await controller?.resolveAgent(sessionId).catch(() => undefined)
    return resolved !== undefined && 'agent' in resolved ? resolved.agent.session : undefined
  }

  @Remote({ mode: 'stream' })
  watchSelection(sessionId: string, signal: AbortSignal): AsyncIterable<SelectionChanged> {
    if (this.sessions.get(sessionId) === undefined) throw new Error('unknown session')
    return selectionStream(
      sessionId,
      signal,
      listener => this.runtime.subscribeSelection(listener),
      () => this.runtime.selectionOf(sessionId),
    )
  }

  @Remote({ mode: 'stream' })
  watchJobs(signal: AbortSignal): AsyncIterable<JobsChanged> {
    return jobsStream(signal, listener => this.runtime.subscribeJobs(listener))
  }

  /** The runtime set changed; a panel re-reads the list. Separate from any session's selection (R7, AC-5). */
  @Remote({ mode: 'stream' })
  watchRuntimes(signal: AbortSignal): AsyncIterable<RuntimesChanged> {
    return runtimesStream(signal, listener => this.runtime.subscribeRuntimes(listener))
  }

  @Remote(WATT_CODE_REMOTE_METHOD)
  async manage(request: ManagementRequest): Promise<ManagementReply> {
    let parsed: ManagementRequest
    try {
      parsed = parseManagementRequest(request)
    } catch (error) {
      return failure('BAD_REQUEST', messageOf(error))
    }
    try {
      switch (parsed.method) {
        case 'list':
          return success(await this.runtime.list())
        case 'sessions.list':
          return success(await this.sessionEntries(parsed.sessionId))
        case 'create':
          return success(await this.facade.create(parsed.sessionId))
        case 'select':
          await this.facade.select(parsed.sessionId, parsed.runtimeId, parsed.expectedCurrent, parsed.discardConfirmed)
          return success(null)
        case 'stop':
          await this.runtime.stop(parsed.runtimeId)
          return success(null)
        case 'logs':
          return success(await this.runtime.logs(parsed.query))
        case 'stopJob':
          await this.runtime.stopJob(parsed.runtimeId, parsed.jobId)
          return success(null)
        case 'jobHistory':
          return success(this.runtime.jobHistory(parsed.runtimeId, parsed.cursor))
        case 'jobLog':
          return success(this.runtime.jobLog(parsed.runtimeId, parsed.jobId, parsed.cursor))
        case 'getLimits': {
          // A damaged record is reported, so the panel can show it; setLimits replaces it.
          const read = this.limits.read()
          return read.error === null ? success(read.limits) : failure('BAD_REQUEST', read.error)
        }
        case 'setLimits':
          return success(await this.limits.set(parsed.limits))
        case 'getSwapSettings': {
          const read = this.swap.read()
          const events = parsed.sessionId === null ? undefined : this.sessions.get(parsed.sessionId)?.snapshotEvents()
          return success({ ...read, contextWindow: events === undefined ? null : foldLedger(events).contextWindow })
        }
        case 'setSwapSettings':
          return success({ settings: await this.swap.set(parsed.settings), contextWindow: null, error: null })
        case 'listServices':
          return success(await this.runtime.listServices())
        case 'addService':
          return success(await this.runtime.addService(parsed.name, parsed.url, parsed.headers, parsed.defaultOn))
        case 'addHostService':
          return success(await this.runtime.addHostService(parsed.name, parsed.defaultOn))
        case 'sessionServices.get':
          return success(this.runtime.getSessionServices(parsed.sessionId))
        case 'sessionServices.set':
          return success(await this.runtime.setSessionService(parsed.sessionId, parsed.registrationId, parsed.on))
        case 'removeService':
          return success(await this.runtime.removeService(parsed.name))
        case 'scanServices':
          return success(await this.runtime.scanServices())
        case 'slots.get':
        case 'slots.check':
        case 'slots.apply': {
          const session = await this.session(parsed.sessionId)
          if (session === undefined) return failure('BAD_REQUEST', 'unknown session')
          if (parsed.method === 'slots.get') return success(this.slots.get(session))
          if (parsed.method === 'slots.check') return success(this.slots.check(session))
          return success(this.slots.apply(session, parsed.slots))
        }
        case 'serviceSections.get':
        case 'serviceSections.set':
        case 'serviceSections.update': {
          const session = await this.session(parsed.sessionId)
          if (session === undefined) return failure('BAD_REQUEST', 'unknown session')
          if (parsed.method === 'serviceSections.get') return success(this.sections.get(session))
          const slots = this.slots.recorded(session)
          if (parsed.method === 'serviceSections.update') return success(this.sections.update(session, slots, parsed.registrationId))
          return success(this.sections.set(session, slots, parsed.registrationId, parsed.sectionId, parsed.order, parsed.include))
        }
        case 'setSectionDefault':
          return success(await this.runtime.setSectionDefault(parsed.name, parsed.sectionId, parsed.order, parsed.include))
      }
    } catch (error) {
      if (error instanceof ManagerError) return failure(error.code, error.message)
      if (error instanceof ProtocolError) return failure('LOG_UNAVAILABLE', error.message)
      return failure('UNREACHABLE', messageOf(error))
    }
  }
}

function success(value: Extract<ManagementReply, { ok: true }>['value']): ManagementReply {
  return { v: 2, ok: true, value }
}

function failure(
  code: 'BUSY' | 'UNREACHABLE' | 'BOUND' | 'NOT_NEW' | 'SELECTION_CHANGED' | 'CONFIRM_REQUIRED' | 'NO_SELECTION' | 'CWD_MISMATCH' | 'BAD_REQUEST' | 'LOG_UNAVAILABLE',
  message: string,
): ManagementReply {
  return { v: 2, ok: false, code, message: message.slice(0, 512) }
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : 'runtime management failed'
}

/** Register the global runtime host. */
export async function apply(ctx: Context, config: Config): Promise<void> {
  if (typeof config.python !== 'string' || !config.python.startsWith('/')) {
    throw new Error('watt-code: config.python must be an absolute Python executable path')
  }
  assertNotOldHome(config)
  const scriptPath = fileURLToPath(new URL('../../runtime/watt_code_runtime/server.py', import.meta.url))
  const identityScriptPath = fileURLToPath(new URL('../identity.py', import.meta.url))
  const store = await RegistryStore.open(ctx.storageDomain)
  const limits = await OutputLimitsStore.open(ctx.storageDomain)
  const sessions = ctx.sessions
  const lookups = ctx as unknown as HostLookups & HostEvents
  const manager = new RuntimeManager(store, ctx.sandbox, ctx.credentials, {
    python: config.python,
    scriptPath,
    identityScriptPath,
    dshHome: resolveDshHome(),
    sessionCwd: sessionId => sessions.get(sessionId)?.header.cwd,
    // Only a session nobody has opened since the host started needs this: its
    // header exists in storage but not in memory (runtime-quick-bind T6).
    sessionCwdResolve: async (sessionId) => {
      const stored = await lookups.get('sessionPersistence')?.list({ signal: new AbortController().signal }).catch(() => undefined)
      return stored?.find(one => one.header.id === sessionId)?.header.cwd
    },
    // Read by name, not injected: a policy reload must not reload the host (runtime-permissions sketch).
    sessionMode: (sessionId) => {
      const session = sessions.get(sessionId)
      return session === undefined ? undefined : lookups.get('sandboxPolicy')?.resolve({ session }).mode
    },
    sessionLoaded: sessionId => sessions.get(sessionId) !== undefined,
    // A cold session is not in memory: what it last recorded is in its stored
    // log, and reading it neither opens nor resumes an agent. Only a log that was
    // read successfully and holds no mode event may fall back to the deployment
    // default: a log this host cannot read, or a value it cannot name, refuses -
    // starting a read-only session's runtime writable is the one mistake that
    // must not be possible.
    sessionModeResolve: async (sessionId) => {
      const persistence = lookups.get('sessionPersistence')
      if (persistence === undefined) return undefined
      const handle = await persistence.open(sessionId, 'read').catch(() => undefined)
      if (handle === undefined) return undefined
      let events: readonly { readonly type?: string, readonly data?: { readonly mode?: string } }[]
      try {
        ({ events } = await handle.read())
      } catch {
        return undefined
      } finally {
        await handle.close().catch(() => undefined)
      }
      const modeEvents = events.filter(event => event.type === 'sandbox/mode')
      // No event at all: the session never changed its permission, so the policy's
      // own fallback applies. An event whose value is missing or unknown is not
      // that case - it means the mode cannot be stated, and it refuses.
      if (modeEvents.length === 0) {
        const policy: { resolve(request?: { session?: unknown }): { mode: 'workspace-write' | 'danger-full-access' | 'read-only' } } | undefined = lookups.get('sandboxPolicy')
        return policy?.resolve().mode
      }
      const recorded = modeEvents.at(-1)?.data?.mode
      if (recorded === 'workspace-write' || recorded === 'danger-full-access' || recorded === 'read-only') return recorded
      return undefined
    },
  })
  const swap = await SwapSettingsStore.open(ctx.storageDomain)
  // The apply record is a DSH plugin record: never model-visible, carried by fork and resume.
  // Imported by name, so the harness's own Context typing does not replace this file's.
  const sessionModule = '@deepseek-ai/dsh-session'
  const records = await import(sessionModule) as { appendPluginRecord(session: unknown, type: string, data: unknown): unknown }
  const sections = new ServiceSections(
    (session, record) => { records.appendPluginRecord(session, SERVICE_SECTIONS_EVENT, record) },
    () => manager.serviceRecords(),
  )
  const slots = new PromptSlots(
    (session, record) => { records.appendPluginRecord(session, PROMPT_SLOTS_EVENT, record) },
    session => sections.copiesOf(session),
    (sessionId, registrationId) => manager.serviceOpen(sessionId, registrationId),
  )
  const delivery = new JobNoticeDelivery(manager, async (sessionId) => {
    const live = lookups.get('agents')?.get(sessionId)
    if (live !== undefined) return live
    const resolved = await lookups.get('sessionController')?.resolveAgent(sessionId).catch(() => undefined)
    return resolved !== undefined && 'agent' in resolved ? resolved.agent : undefined
  })
  const service = new RuntimeService(ctx, manager, limits, swap, slots, sections, delivery, config.oldHome)
  // A person interrupting this process (Ctrl-C) may want the runtimes stopped
  // too, and only this process can record that. SIGTERM is a supervisor's or the
  // stop script's request and never asks: a stop through those reads as a crash,
  // which is the script's documented meaning.
  let interrupted = false
  const markInterrupt = (): void => { interrupted = true }
  process.prependListener('SIGINT', markInterrupt)
  ctx.effect(() => () => {
    process.off('SIGINT', markInterrupt)
    return interrupted ? service.askAndStopForShutdown() : Promise.resolve()
  }, 'watt-code-runtime: shutdown question')
  // The browser goes through the same facade as the host's own callers.
  new RuntimeRemote(ctx, manager, sessions, limits, swap, slots, sections, service)
  ctx.typert.register({
    ...hostContribution(),
    invocations: [...hostContribution().invocations, selectionDescriptor(), jobsDescriptor(), runtimesDescriptor()],
  })
  // Tried again before every scan and new runtime, whose errors then carry the owner's fix.
  await manager.ensureRelay().catch(() => undefined)
  await manager.sweepDeadRuntimes()
  manager.startSweep()
  // Job ends of bound runtimes must reach the host even before the next execute.
  void manager.connectBound()
  // Job notices, once per process: subscribed only when the session's agent can
  // be found or resumed, so the subscribe-time poke after a restart is not lost.
  lookups.inject(['agents', 'sessionController'], (scoped) => {
    // Idle: what the turn committed can be acknowledged.
    scoped.on('agent/status', ({ agent, status }) => {
      if (status === 'idle') delivery.poke(agent.session.header.id)
    })
    scoped.effect(() => manager.subscribeJobEnded(sessionId => { delivery.poke(sessionId) }), 'watt-code-runtime: background job notices')
  })
  // R6a: a permission switch changes what list() reports for the session's runtime.
  lookups.on('session/event', (session, event) => {
    if (event.type === 'sandbox/mode') manager.sessionModeChanged(session.header.id)
  })
  ctx.effect(() => () => { manager.dispose() }, 'watt-code-runtime: manager disposal')
}
