/**
 * Browser half of the runtime panel.
 *
 * The sidebar pane lists runtimes with create/stop/logs (the only place a
 * runtime is created); the composer's left tool row carries a dropdown of
 * `new` runtimes and owns the runtime-change stream; while a watt-code session
 * has no usable selection, sending is locked (Enter and the Send button) but
 * the draft stays editable. Every action goes through the authenticated
 * `wattCodeRuntime.manage` Remote endpoint.
 */

import { createElement, useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { IconSettingsOutlineRegular, useDismissOnOutsidePointer } from '@deepseek-ai/dsh-client-ui-primitives'
import type {
  JobHistoryPage,
  JobId,
  JobLogPage,
  JobRecord,
  LogPage,
  LogRecord,
  ManagementReply,
  ManagementRequest,
  OutputLimits,
  RuntimeId,
  RuntimeSummary,
  JobsChanged,
  SelectionChanged,
  ServiceListing,
  ServicesReply,
  SessionEntry,
  SwapSettingsReply,
} from '../runtime-protocol.js'
import type { HostOfferListing } from '../host-services.js'
import { clientContribution } from '../remote-descriptor.js'
import { DEFAULT_OUTPUT_LIMITS, OUTPUT_LIMIT_CHOICES, headerProblems } from '../runtime-protocol.js'
import { ORDER_MAX } from '../prompt-slots-protocol.js'
import { ServiceAllowlist } from './service-allowlist-view.js'
import { parseServiceSectionsReply, parseSessionServicesReply } from '../runtime-protocol.js'
import { ComposerJobs } from './composer-jobs-view.js'
import { bindSessions, shortId } from './batch-bind.js'
import { ExecuteCodeView, TOOL_NAME } from './execute-code-view.js'
import { FinalNodeView, FinalToolRow } from './final-view.js'
import { finalDefinition, FINAL_NODE_KIND } from '../final-definition.js'
import { waitDefinition, WAIT_NODE_KIND } from '../wait-definition.js'
import { swapDefinition, SWAP_NODE_KIND } from '../swap-definition.js'
import { SwapNoticeView } from './swap-view.js'
import { SlotsBubble } from './slots-view.js'
import type { SwapSettings } from '../swap-plan.js'
import { DEFAULT_SWAP_SETTINGS } from '../swap-plan.js'
import type { SwapField, SwapSaver } from './swap-settings-saver.js'
import { createSwapSaver } from './swap-settings-saver.js'
import { jobsDescriptor, selectionDescriptor } from '../selection-descriptor.js'

export const inject = ['remote', 'slots', 'sidebarRight', 'sidebarRightTabs', 'uiConversation']

const TAB_ID = 'watt-code-runtime'
const TAB_KIND = 'watt-code-runtime'
const CANCELLING_RELIST_MS = 1000
const LOCKED_HINT = 'No runtime selected; sending is locked'
const SWITCH_CONFIRM = 'This permanently discards every variable of the current runtime and cannot be undone.'
/** The unlink button's confirmation: stopping is not a detach, and the variables are gone. */
const STOP_CONFIRM = 'Stop this runtime now? Every variable in it is discarded and cannot be recovered; the files are not affected.'
/** A 24px borderless icon button in the composer's tool row; the gear already uses these values. */
const ICON_BUTTON_STYLE = {
  display: 'inline-flex',
  alignItems: 'center',
  justifyContent: 'center',
  width: 24,
  height: 24,
  padding: 0,
  border: 0,
  borderRadius: 6,
  background: 'transparent',
  color: 'var(--dsw-alias-label-secondary)',
  cursor: 'pointer',
} as const

/** The orange label on a runtime whose services changed after it was created. */
const STALE_STYLE = { color: '#b45309', background: 'rgba(245, 158, 11, 0.16)', border: '1px solid rgba(245, 158, 11, 0.6)', borderRadius: 4, padding: '0 6px' }

/** How many service names the composer notice lists; the runtime's row in the panel lists all. */
const STALE_NAMES_SHOWN = 3

function staleText(names: readonly string[], shown: number = names.length): string {
  const listed = names.slice(0, shown).join(', ')
  const more = names.length > shown ? `, +${String(names.length - shown)} more` : ''
  // The composer has no dropdown any more (R5): a bound session stops its
  // runtime first, then creates the one that sees the new services.
  return `Services changed; stop this runtime and create a new one to use them: ${listed}${more}`
}

/** runtime-permissions R4: the session's mode no longer matches the mode the runtime was started under. */
function permissionText(mode: string, sandbox: string): string {
  return `Permission changed to ${mode}; this runtime runs under ${sandbox}. Create a new runtime, or switch the permission to ${sandbox}.`
}

/**
 * The orange lines at the top of the composer card, in order: no runtime (or
 * a permission mismatch, R5) first, then changed services.
 */
export function composerNotices(view: Pick<SelectionState, 'known' | 'current' | 'permission' | 'stale'>): [string, string][] {
  const unselected = !(view.known && view.current !== null)
  return [
    ...(unselected ? [['locked', LOCKED_HINT] as [string, string]] : []),
    ...(unselected || view.permission === null ? [] : [['permission', `${permissionText(view.permission.mode, view.permission.sandbox)} Sending is locked.`] as [string, string]]),
    ...(view.stale.length === 0 ? [] : [['stale', staleText(view.stale, STALE_NAMES_SHOWN)] as [string, string]]),
  ]
}

const STATE_LABEL: Record<RuntimeSummary['state'], string> = { 'new': 'new', 'in-use': 'in use', 'dead': 'dead' }

/** What the DSH client Remote resolves every direct call to (carrier failures folded in). */
type RemoteResult<T> = { readonly ok: true, readonly value: T } | { readonly ok: false, readonly error: { readonly message: string } }

interface RuntimeClient {
  $mount(contribution: unknown): Promise<() => Promise<void>>
  wattCodeRuntime: {
    manage(request: ManagementRequest): Promise<RemoteResult<ManagementReply>>
    watchSelection(sessionId: string, signal?: AbortSignal): AsyncIterable<SelectionChanged>
    watchJobs(signal?: AbortSignal): AsyncIterable<JobsChanged>
    watchRuntimes(signal?: AbortSignal): AsyncIterable<unknown>
  }
}

interface SlotsLike {
  inject(key: string, callback: () => unknown): () => void
  register(options: Record<string, unknown>, component: unknown): () => void
}

interface SidebarRightLike {
  openTabIn(sessionId: string, kind: string): void
}

interface SidebarRightTabsLike {
  register(definition: Record<string, unknown>): () => void
}

interface UiConversationLike {
  events: { register(definition: unknown): () => void }
}

interface ClientContextLike {
  remote: RuntimeClient
  slots: SlotsLike
  uiConversation: UiConversationLike
  sidebarRight: SidebarRightLike
  sidebarRightTabs: SidebarRightTabsLike
  effect(callback: () => void | (() => void), label: string): unknown
  inject(names: string[], callback: (child: ClientContextLike) => void): PromiseLike<void> & { dispose(): Promise<void> }
}

/** Per-session view: `options` are the selectable (new) runtime ids. */
interface SelectionState {
  known: boolean
  current: RuntimeId | null
  options: readonly RuntimeId[]
  generation: number
  /** The changed services of the current runtime. */
  stale: readonly string[]
  /** The current runtime's permission mismatch (R3), or null. */
  permission: { mode: string, sandbox: string } | null
  /** Every live runtime's changed services and permission mismatch, so a change in any of them republishes. */
  staleKey: string
}

interface PanelProps {
  sessionId: string
  remote: RuntimeClient
  store: SelectionStore
}

interface InputProps {
  sessionId: string
  remote: RuntimeClient
  store: SelectionStore
}

/** One management call; a carrier failure becomes an UNREACHABLE reply. */
async function manage(remote: RuntimeClient, request: ManagementRequest): Promise<ManagementReply> {
  const result = await remote.wattCodeRuntime.manage(request)
  return result.ok ? result.value : { v: 2, ok: false, code: 'UNREACHABLE', message: result.error.message }
}

function sameIds(a: readonly RuntimeId[], b: readonly RuntimeId[]): boolean {
  return a.length === b.length && a.every((id, index) => id === b[index])
}

class SelectionStore {
  private readonly states = new Map<string, SelectionState>()
  private readonly listeners = new Set<() => void>()
  private readonly serviceListeners = new Set<() => void>()

  subscribeServices(listener: () => void): () => void {
    this.serviceListeners.add(listener)
    return () => { this.serviceListeners.delete(listener) }
  }

  servicesChanged(): void {
    for (const listener of this.serviceListeners) listener()
  }

  state(sessionId: string): SelectionState {
    return this.states.get(sessionId) ?? { known: false, current: null, options: [], generation: 0, stale: [], permission: null, staleKey: '' }
  }

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }

  private set(sessionId: string, next: SelectionState): void {
    this.states.set(sessionId, next)
    for (const listener of this.listeners) listener()
  }

  /** Lock sending immediately (selection unknown) and drop in-flight list replies. */
  markUnknown(sessionId: string): void {
    const current = this.state(sessionId)
    this.set(sessionId, { ...current, known: false, generation: current.generation + 1 })
  }

  /**
   * Re-read the runtime list. Never selects anything; an unchanged view is not
   * republished, and an unchanged option list keeps its identity.
   */
  async refresh(sessionId: string, remote: RuntimeClient): Promise<void> {
    const generation = this.state(sessionId).generation
    const reply = await manage(remote, { v: 2, method: 'list' })
    const before = this.state(sessionId)
    if (before.generation !== generation) return
    if (!reply.ok) {
      if (before.known) this.set(sessionId, { ...before, known: false })
      return
    }
    const summaries = reply.value as RuntimeSummary[]
    const current = summaries.find(summary => summary.sessionId === sessionId && summary.state === 'in-use')?.id ?? null
    const fresh = summaries.filter(summary => summary.state === 'new').map(summary => summary.id)
    const options = sameIds(fresh, before.options) ? before.options : fresh
    const staleKey = JSON.stringify(summaries
      .filter(summary => summary.staleServices.length > 0 || summary.permissionChanged !== null)
      .map(summary => [summary.id, summary.staleServices, summary.permissionChanged]))
    if (before.known && before.current === current && options === before.options && before.staleKey === staleKey) return
    const mine = summaries.find(summary => summary.id === current)
    const stale = mine?.staleServices ?? []
    const permission = mine === undefined || mine.permissionChanged === null ? null : { mode: mine.permissionChanged, sandbox: mine.sandbox }
    this.set(sessionId, { known: true, current, options, generation, stale, permission, staleKey })
  }
}

function errorText(reply: ManagementReply): string | undefined {
  return reply.ok ? undefined : `${reply.code}: ${reply.message}`
}

function summaryLine(summary: RuntimeSummary): string {
  const session = summary.sessionId === null ? 'unbound' : summary.sessionId
  const availability = summary.availability === null ? '-' : summary.availability
  return `${shortId(summary.id)} · ${STATE_LABEL[summary.state]} · ${availability} · ${session}`
}

async function createRuntime(remote: RuntimeClient, sessionId: string, store: SelectionStore): Promise<string | undefined> {
  const reply = await manage(remote, { v: 2, method: 'create', sessionId })
  await store.refresh(sessionId, remote)
  return errorText(reply)
}

/**
 * Create a runtime for the session and select it: one path for the session's
 * own button and for every row of the recovery list (R4, R5). Only a session
 * with no selection is bound, so an existing one is never replaced.
 */
async function bindSession(
  remote: RuntimeClient,
  store: SelectionStore,
  sessionId: string,
): Promise<{ runtimeId?: RuntimeId, displaced?: boolean, error?: string }> {
  const created = await manage(remote, { v: 2, method: 'create', sessionId })
  if (!created.ok) {
    await store.refresh(sessionId, remote)
    return { error: `${created.code}: ${created.message}` }
  }
  const runtimeId = (created.value as RuntimeSummary).id
  const selected = await manage(remote, {
    v: 2,
    method: 'select',
    sessionId,
    runtimeId,
    expectedCurrent: null,
    discardConfirmed: false,
  })
  if (!selected.ok) {
    // Only a lost CAS means the runtime is displaced: the host refused because
    // the session's selection changed, so this runtime was created for nothing
    // and dies right here, the same rule a switched-out runtime follows. Any
    // other failure (a reply lost after the host DID bind it, an unreachable
    // carrier) must not stop what may be the session's own selection.
    if (selected.code !== 'SELECTION_CHANGED') {
      await store.refresh(sessionId, remote)
      return { runtimeId, error: `${selected.code}: ${selected.message}` }
    }
    const stopped = await manage(remote, { v: 2, method: 'stop', runtimeId })
    await store.refresh(sessionId, remote)
    return {
      runtimeId,
      displaced: true,
      error: stopped.ok ? undefined : `cleanup of runtime ${shortId(runtimeId)} failed: ${stopped.code}: ${stopped.message}`,
    }
  }
  await store.refresh(sessionId, remote)
  return { runtimeId }
}

async function selectRuntime(
  remote: RuntimeClient,
  store: SelectionStore,
  sessionId: string,
  runtimeId: RuntimeId,
  current: RuntimeId | null,
): Promise<string | undefined> {
  let confirmed = false
  if (current !== null) {
    if (!confirm(SWITCH_CONFIRM)) return undefined
    confirmed = true
  }
  const reply = await manage(remote, {
    v: 2,
    method: 'select',
    sessionId,
    runtimeId,
    expectedCurrent: current,
    discardConfirmed: confirmed,
  })
  await store.refresh(sessionId, remote)
  return errorText(reply)
}

/** Paths are plain selectable text so they can be copied. */
const PATH_STYLE = { fontFamily: 'monospace', fontSize: 11, opacity: 0.75, userSelect: 'text', wordBreak: 'break-all' }

const ENDING_TEXT: Record<NonNullable<JobRecord['ending']>, string> = {
  exit: 'exit',
  killed: 'killed by the model',
  stopped: 'stopped by the user',
  timeout: 'timed out',
  returned: 'returned',
  raised: 'raised an exception',
  cancelled: 'cancelled',
}

/** A history row's status: running, how it ended, or lost with a dead runtime. */
function jobStatus(job: JobRecord, runtimeState: RuntimeSummary['state'] | undefined): string {
  if (job.ending === null) return runtimeState === 'dead' ? 'end not recorded' : 'running'
  if (!('kind' in job) && job.ending === 'exit') return `exit ${String(job.returncode)}`
  return ENDING_TEXT[job.ending]
}

/** mm:ss since an ISO start time (hours fold into minutes). */
function elapsed(startedAt: string, now: number): string {
  const seconds = Math.max(0, Math.floor((now - Date.parse(startedAt)) / 1000))
  return `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`
}

/**
 * What a service handed out as instructions, under its status line
 * (service-instructions R7): nothing when it sends none, one error line when
 * they cannot be used, else one native <details> per section. The browser
 * keeps the open state; nothing here edits, orders or switches a section.
 */
function serviceInstructions(service: ServiceListing, saveDefault: SaveSectionDefault): unknown {
  const instructions = service.instructions
  if (instructions === null) return null
  return createElement('div', { 'key': 'instructions', 'data-watt-instructions': service.name }, 'error' in instructions
    ? createElement('div', { style: { color: 'var(--dsw-alias-state-error-primary)', userSelect: 'text' } }, `Instructions not used: ${instructions.error}`)
    : instructions.sections.flatMap(section => [
        createElement('details', { 'key': section.id, 'data-watt-instruction': section.id }, [
          createElement('summary', { key: 'summary', style: { cursor: 'pointer' } }, `${section.title} · ${String(new TextEncoder().encode(section.text).length)} bytes`),
          createElement('div', { key: 'text', style: { fontSize: 11, fontFamily: 'monospace', whiteSpace: 'pre-wrap', maxHeight: 240, overflow: 'auto', userSelect: 'text' } }, section.text),
        ]),
        createElement(SectionDefaults, {
          key: `${section.id} defaults`,
          service: service.name,
          sectionId: section.id,
          stored: (Object.hasOwn(service.sectionDefaults, section.id) ? service.sectionDefaults[section.id] : undefined) ?? { order: null, include: true },
          save: saveDefault,
        }),
      ]))
}

/** Saves one section's defaults; resolves to why it was refused, or null. */
type SaveSectionDefault = (service: string, sectionId: string, order: number | null, include: boolean) => Promise<string | null>

/**
 * A section's global defaults (service-instructions-prompt R6): the order new
 * sessions give it and whether they carry it. The order is typed by the user,
 * never supplied by code; while it is empty the field is red and the section
 * is copied into no session. Saved on Enter or when the field is left.
 */
function SectionDefaults(props: { service: string, sectionId: string, stored: { order: number | null, include: boolean }, save: SaveSectionDefault }): unknown {
  const stored = props.stored.order === null ? '' : String(props.stored.order)
  const [typed, setTyped] = useState(stored)
  const [refusal, setRefusal] = useState<string | null>(null)
  useEffect(() => { setTyped(stored) }, [stored])
  const text = typed.trim()
  const order = text === '' ? null : /^\d+$/.test(text) && Number(text) <= ORDER_MAX ? Number(text) : undefined
  // Red while there is no usable order, and while what is typed was refused (it is not what is stored).
  const invalid = order === undefined || order === null || refusal !== null
  const commit = (): void => {
    if (order === undefined || text === stored) return
    void props.save(props.service, props.sectionId, order, props.stored.include).then(setRefusal)
  }
  return createElement('div', { 'data-watt-section-default': `${props.service}/${props.sectionId}`, 'style': { display: 'flex', flexWrap: 'wrap', gap: 10, alignItems: 'center', fontSize: 12, margin: '2px 0 6px 14px' } }, [
    createElement('label', { key: 'order' }, [
      'Default order ',
      createElement('input', {
        'key': 'input',
        'data-watt-section-default-order': '',
        'inputMode': 'numeric',
        'aria-invalid': invalid,
        'value': typed,
        'style': { width: 56, font: 'inherit', padding: '1px 4px', borderRadius: 4, background: 'transparent', color: 'inherit', border: `1px solid ${invalid ? 'var(--dsw-alias-state-error-primary)' : 'var(--dsw-alias-border-l2)'}` },
        'onChange': (event: { target: { value: string } }) => { setTyped(event.target.value); setRefusal(null) },
        'onBlur': commit,
        'onKeyDown': (event: { key: string }) => { if (event.key === 'Enter') commit() },
      }),
    ]),
    createElement('label', { key: 'include' }, [
      createElement('input', {
        'key': 'check',
        'data-watt-section-default-include': '',
        'type': 'checkbox',
        'checked': props.stored.include,
        'onChange': () => { void props.save(props.service, props.sectionId, props.stored.order, !props.stored.include).then(setRefusal) },
      }),
      ' Include by default',
    ]),
    refusal === null ? null : createElement('div', { 'key': 'refusal', 'role': 'alert', 'data-watt-section-default-refusal': '', 'style': { flexBasis: '100%', color: 'var(--dsw-alias-state-error-primary)', userSelect: 'text' } }, refusal),
  ])
}

const SECTION_HEADING_STYLE = { fontSize: 12, fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.04em', opacity: 0.7, marginBottom: 6 }

/**
 * An offered host service's name. Its description is not text in the row (it
 * squeezed the checkbox beside it): it appears under the name once the pointer
 * has rested there for a second. A native `title` waits longer and cannot be set.
 */
function OfferName(props: { offer: HostOfferListing }): unknown {
  const [shown, setShown] = useState(false)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const hide = (): void => {
    clearTimeout(timer.current)
    setShown(false)
  }
  useEffect(() => () => { clearTimeout(timer.current) }, [])
  return createElement('span', {
    style: { position: 'relative', fontWeight: 600, flex: '0 0 auto', cursor: 'default' },
    onMouseEnter: () => { timer.current = setTimeout(() => { setShown(true) }, 1000) },
    onMouseLeave: hide,
  }, [
    props.offer.name,
    shown
      ? createElement('span', {
          'key': 'description',
          'role': 'tooltip',
          'data-watt-host-offer-description': props.offer.name,
          'style': { position: 'absolute', left: 0, top: '100%', zIndex: 10, width: 'max-content', maxWidth: 320, marginTop: 4, padding: '4px 8px', fontWeight: 400, fontSize: 12, background: 'var(--dsw-specific-menu)', border: '1px solid var(--dsw-alias-border-l1)', borderRadius: 6, boxShadow: 'var(--dsw-elevation-prominent)' },
        }, props.offer.description)
      : null,
  ])
}

/** One service's status line: connected, unreachable, or not generated, with the reason. */
function serviceStatus(service: ServiceListing): string {
  const scan = service.scan
  if (scan === null) return 'Not scanned'
  if (scan.ok) return `Connected · ${String(scan.functions)} function${scan.functions === 1 ? '' : 's'}`
  const unreachable = 'cannot read the service: '
  return scan.error.startsWith(unreachable) ? `Unreachable: ${scan.error.slice(unreachable.length)}` : `Generation failed: ${scan.error}`
}

/** The panel's Services tab: list, add, remove and rescan the registered services. */
function ServicesView(props: PanelProps): unknown {
  const [services, setServices] = useState<ServiceListing[]>([])
  const [offers, setOffers] = useState<HostOfferListing[]>([])
  const [error, setError] = useState<string | null>(null)
  const [defaultOn, setDefaultOn] = useState(true)
  const [hostDefaults, setHostDefaults] = useState<Record<string, boolean>>({})
  const [name, setName] = useState('')
  const [url, setUrl] = useState('')
  const [headers, setHeaders] = useState<Array<{ name: string, value: string }>>([])
  const [headerErrors, setHeaderErrors] = useState<Array<string | null>>([])
  const [busy, setBusy] = useState(false)

  const call = async (request: ManagementRequest): Promise<boolean> => {
    try {
      const reply = await manage(props.remote, request)
      if (reply.ok) {
        const value = reply.value as ServicesReply
        setServices(value.services)
        setOffers(value.offers)
      }
      if (request.method === 'addService' || request.method === 'addHostService' || request.method === 'removeService') props.store.servicesChanged()
      setError(errorText(reply) ?? null)
      return reply.ok
    } catch (cause) {
      setError(String(cause))
      return false
    }
  }
  const saveSectionDefault: SaveSectionDefault = async (service, sectionId, order, include) => {
    try {
      const reply = await manage(props.remote, { v: 2, method: 'setSectionDefault', name: service, sectionId, order, include })
      if (!reply.ok) return reply.message
      const value = reply.value as ServicesReply
      setServices(value.services)
      setOffers(value.offers)
      // A default order decides what Update would copy: the box re-reads what the host says now
      // (services-box-collapse R1, R4). A read only; the box decides nothing itself.
      props.store.servicesChanged()
      return null
    } catch (cause) {
      return String(cause)
    }
  }
  const scan = async (notify = false): Promise<void> => {
    setBusy(true)
    const scanned = await call({ v: 2, method: 'scanServices' })
    setBusy(false)
    // A rescan can hand out other instructions: tell the box, which only re-reads (services-box-collapse
    // R1). The tab's own opening scan does not: nothing has changed yet.
    if (notify && scanned) props.store.servicesChanged()
  }

  // Opening the tab scans once; later registry changes only re-read the list.
  useEffect(() => {
    void scan()
    return props.store.subscribe(() => { void call({ v: 2, method: 'listServices' }) })
  }, [])

  // A row left completely blank is not a header.
  const filled = headers.filter(row => row.name !== '' || row.value !== '')
  const add = async (): Promise<void> => {
    const problems = headerProblems(filled)
    setHeaderErrors(headers.map(row => (row.name === '' && row.value === '' ? null : problems[filled.indexOf(row)] ?? null)))
    if (problems.some(problem => problem !== null)) return
    setBusy(true)
    if (await call({ v: 2, method: 'addService', name, url, headers: filled, defaultOn })) {
      setName('')
      setUrl('')
      setHeaders([])
      setDefaultOn(true)
      setHeaderErrors([])
    }
    setBusy(false)
  }
  const hostDefault = (name: string) => (Object.hasOwn(hostDefaults, name) ? hostDefaults[name] : undefined) ?? true
  const addHost = async (hostName: string): Promise<void> => {
    setBusy(true)
    if (await call({ v: 2, method: 'addHostService', name: hostName, defaultOn: hostDefault(hostName) })) {
      setHostDefaults(previous => Object.fromEntries(Object.entries(previous).filter(([key]) => key !== hostName)))
    }
    setBusy(false)
  }
  const editHeader = (index: number, change: Partial<{ name: string, value: string }>): void => {
    setHeaders(headers.map((row, at) => (at === index ? { ...row, ...change } : row)))
  }
  const removeHeader = (index: number): void => {
    setHeaders(headers.filter((_, at) => at !== index))
    setHeaderErrors(headerErrors.filter((_, at) => at !== index))
  }

  const defaultCheckbox = (checked: boolean, update: (checked: boolean) => void) => createElement('label', { key: 'default-on' }, [
    createElement('input', { key: 'check', 'data-watt-default-on': '', type: 'checkbox', checked, disabled: busy, onChange: (event: { target: { checked: boolean } }) => { update(event.target.checked) } }),
    ' On by default',
  ])
  return createElement('div', { 'data-watt-services': busy ? 'busy' : 'ready' }, [
    // Two areas with a heading each: what can be added, and what is registered.
    createElement('div', { key: 'add-heading', style: SECTION_HEADING_STYLE }, 'Add a service'),
    createElement('div', { key: 'form', style: { display: 'flex', gap: 6, marginBottom: 8, flexWrap: 'wrap' } }, [
      createElement('input', { 'key': 'name', 'aria-label': 'Service name', 'placeholder': 'name', 'value': name, 'style': { flex: '0 1 90px' }, 'onChange': (event: { target: { value: string } }) => { setName(event.target.value) } }),
      createElement('input', { 'key': 'url', 'aria-label': 'Service address', 'placeholder': 'http://127.0.0.1:8931/mcp', 'value': url, 'style': { flex: '1 1 180px' }, 'onChange': (event: { target: { value: string } }) => { setUrl(event.target.value) } }),
      defaultCheckbox(defaultOn, setDefaultOn),
      createElement('button', { key: 'add', type: 'button', disabled: busy, onClick: () => { void add() } }, 'Add'),
      createElement('button', { key: 'refresh', type: 'button', disabled: busy, onClick: () => { void scan(true) } }, 'Refresh'),
    ]),
    createElement('div', { 'key': 'headers', 'data-watt-headers': '', 'style': { marginBottom: 8 } }, [
      createElement('div', { key: 'label', style: { fontSize: 12, opacity: 0.8, marginBottom: 4 } }, 'Headers'),
      ...headers.map((row, index) => createElement('div', { 'key': `row-${String(index)}`, 'data-watt-header-row': String(index), 'style': { marginBottom: 4 } }, [
        createElement('div', { key: 'inputs', style: { display: 'flex', gap: 6 } }, [
          createElement('input', { 'key': 'name', 'aria-label': `Header ${String(index + 1)} name`, 'placeholder': 'Authorization', 'value': row.name, 'style': { flex: '0 1 120px' }, 'onChange': (event: { target: { value: string } }) => { editHeader(index, { name: event.target.value }) } }),
          createElement('input', { 'key': 'value', 'aria-label': `Header ${String(index + 1)} value`, 'type': 'password', 'autoComplete': 'off', 'placeholder': 'value', 'value': row.value, 'style': { flex: '1 1 160px' }, 'onChange': (event: { target: { value: string } }) => { editHeader(index, { value: event.target.value }) } }),
          createElement('button', { 'key': 'remove', 'type': 'button', 'aria-label': `Remove header ${String(index + 1)}`, 'disabled': busy, 'onClick': () => { removeHeader(index) } }, 'Remove'),
        ]),
        headerErrors[index] === null || headerErrors[index] === undefined
          ? null
          : createElement('p', { key: 'error', role: 'alert', style: { margin: '2px 0 0', fontSize: 12, color: 'var(--dsw-alias-state-error-primary)' } }, headerErrors[index]),
      ])),
      createElement('button', { key: 'add-header', type: 'button', disabled: busy, onClick: () => { setHeaders([...headers, { name: '', value: '' }]) } }, 'Add header'),
    ]),
    // host-services R2: offered host services not registered yet; none, no row.
    offers.length === 0 ? null : createElement('div', { 'key': 'offers', 'data-watt-host-offers': '', 'style': { marginBottom: 8 } }, [
      createElement('div', { key: 'label', style: { fontSize: 12, opacity: 0.8, marginBottom: 4 } }, 'Host services'),
      ...offers.map(offer => createElement('div', { 'key': offer.name, 'data-watt-host-offer': offer.name, 'style': { display: 'flex', gap: 8, alignItems: 'baseline', marginBottom: 4 } }, [
        createElement(OfferName, { key: 'name', offer }),
        createElement('span', { key: 'spacer', style: { flex: '1 1 auto' } }),
        defaultCheckbox(hostDefault(offer.name), checked => { setHostDefaults(previous => ({ ...previous, [offer.name]: checked })) }),
        createElement('button', { key: 'add', type: 'button', disabled: busy, onClick: () => { void addHost(offer.name) } }, 'Add'),
      ])),
    ]),
    error === null ? null : createElement('p', { key: 'error', role: 'alert', style: { color: 'var(--dsw-alias-state-error-primary)' } }, error),
    createElement('div', { 'key': 'registered-heading', 'data-watt-registered-heading': '', 'style': { ...SECTION_HEADING_STYLE, marginTop: 16, paddingTop: 10, borderTop: '2px solid var(--dsw-alias-border-l1)' } }, 'Registered services'),
    services.length === 0
      ? createElement('p', { key: 'empty' }, busy ? 'Scanning…' : 'No services registered')
      : createElement('div', { key: 'rows', style: { borderTop: '1px solid var(--dsw-alias-border-l1)' } }, services.map(service =>
          createElement('div', { 'key': service.name, 'data-watt-service': service.name, 'style': { padding: '6px 8px', borderBottom: '1px solid var(--dsw-alias-border-l1)' } }, [
            createElement('div', { key: 'line', style: { display: 'flex', gap: 8, alignItems: 'baseline' } }, [
              createElement('span', { key: 'name', style: { fontWeight: 600 } }, service.name),
              service.defaultOn ? null : createElement('span', { key: 'default', 'data-watt-service-default': service.name }, 'off by default'),
              service.scan?.ok === true && service.scan.title !== null
                ? createElement('span', { key: 'title', style: { opacity: 0.8 } }, [service.scan.title, service.scan.version].filter(part => part !== null).join(' '))
                : null,
              createElement('span', { key: 'spacer', style: { flex: '1 1 auto' } }),
              createElement('button', { key: 'remove', type: 'button', disabled: busy, onClick: () => { void call({ v: 2, method: 'removeService', name: service.name }) } }, 'Remove'),
            ]),
            createElement('div', { key: 'url', style: PATH_STYLE }, service.kind === 'host' ? 'host service' : service.url),
            service.kind === 'host' || service.headers.length === 0
              ? null
              : createElement('div', { 'key': 'headers', 'data-watt-service-headers': '', 'style': { fontSize: 11, opacity: 0.8 } }, service.headers.map(header => `${header.name}: ${header.set ? 'set' : 'missing'}`).join(' · ')),
            createElement('div', {
              key: 'status',
              style: service.scan !== null && !service.scan.ok ? { color: 'var(--dsw-alias-state-error-primary)', userSelect: 'text' } : undefined,
            }, serviceStatus(service)),
            serviceInstructions(service, saveSectionDefault),
          ]))),
  ])
}

/** Where a group lives, under its name: the repository directory or the directory sessions use. */
function groupPath(entries: readonly SessionEntry[], group: SessionEntry['group']): string {
  if (group.kind === 'git') return group.commonDir.replace(/\/\.git$/, '')
  const cwd = entries.find(entry => entry.cwd !== null)?.cwd
  return cwd ?? group.workspaceId
}

interface SessionGroupView {
  key: string
  title: string
  path: string
  entries: SessionEntry[]
}

/** The host's order, split into the sections the panel draws; the order is preserved. */
function sessionGroups(entries: readonly SessionEntry[]): SessionGroupView[] {
  const groups: SessionGroupView[] = []
  for (const entry of entries) {
    const key = entry.group.kind === 'git' ? `git:${entry.group.commonDir}` : `workspace:${entry.group.workspaceId}`
    const last = groups[groups.length - 1]
    if (last !== undefined && last.key === key) last.entries.push(entry)
    else groups.push({ key, title: entry.groupTitle, path: groupPath([entry], entry.group), entries: [entry] })
  }
  return groups
}

/** "3h" / "2d" since the session's last message. */
function sinceText(time: number, now: number): string {
  const minutes = Math.max(0, Math.floor((now - time) / 60000))
  if (minutes < 60) return `${String(minutes)}m`
  const hours = Math.floor(minutes / 60)
  return hours < 24 ? `${String(hours)}h` : `${String(Math.floor(hours / 24))}d`
}

/**
 * A broken link at 14px, drawn inline: a chain whose two halves are crossed
 * out. The icon set this bundle may reach has no unlink glyph, and a hand-drawn
 * outline keeps the weight of the gear beside it.
 */
function brokenLinkGlyph(): unknown {
  return createElement('svg', {
    width: 14,
    height: 14,
    viewBox: '0 0 16 16',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 1.4,
    strokeLinecap: 'round',
    'aria-hidden': true,
  }, [
    createElement('path', { key: 'upper', d: 'M7.2 4.6 8.4 3.4a2.4 2.4 0 0 1 3.4 3.4l-1.2 1.2' }),
    createElement('path', { key: 'lower', d: 'M8.8 11.4 7.6 12.6a2.4 2.4 0 0 1-3.4-3.4l1.2-1.2' }),
    createElement('path', { key: 'slash', d: 'M2.6 2.6 13.4 13.4' }),
  ])
}

/** The panel's Recover tab: pick targets, then bind them in one submission (R3–R4). */
function SessionsView(props: PanelProps): unknown {
  const [groups, setGroups] = useState<SessionGroupView[]>([])
  const [chosen, setChosen] = useState<ReadonlySet<string>>(new Set())
  const [outcome, setOutcome] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [now, setNow] = useState(Date.now())

  const load = async (decide: boolean): Promise<void> => {
    try {
      const reply = await manage(props.remote, { v: 2, method: 'sessions.list', sessionId: props.sessionId })
      if (!reply.ok) {
        setError(`${reply.code}: ${reply.message}`)
        return
      }
      const entries = reply.value as SessionEntry[]
      setError(null)
      setGroups(sessionGroups(entries))
      setNow(Date.now())
      if (decide) setChosen(new Set(entries.filter(entry => entry.preselected).map(entry => entry.sessionId)))
    } catch (cause) {
      setError(String(cause))
    }
  }

  // Opening the tab reads the list; it never creates or selects anything.
  useEffect(() => {
    void load(true)
    return props.store.subscribe(() => { void load(false) })
  }, [])

  const unboundOf = (group: { entries: SessionEntry[] }): string[] =>
    group.entries.filter(entry => entry.current === null).map(entry => entry.sessionId)

  /** Bind each chosen session on its own: a failing row never blocks the others (R4). */
  const bind = async (ids: readonly string[]): Promise<void> => {
    if (ids.length === 0 || busy) return
    setBusy(true)
    const { listError } = await bindSessions({
      ids,
      outcome,
      list: () => manage(props.remote, { v: 2, method: 'sessions.list', sessionId: props.sessionId }),
      bind: sessionId => bindSession(props.remote, props.store, sessionId),
      onProgress: results => { setOutcome(results) },
    })
    setBusy(false)
    if (listError !== undefined) {
      // Keep the error and the checks so the person can retry.
      setError(listError)
      return
    }
    setChosen(new Set())
    await load(false)
  }

  const toggle = (sessionId: string, checked: boolean): void => {
    const next = new Set(chosen)
    if (checked) next.add(sessionId)
    else next.delete(sessionId)
    setChosen(next)
  }

  const rows = groups.map(group => createElement('section', {
    key: group.key,
    'data-watt-session-group': group.key,
    style: { marginBottom: 10 },
  }, [
    createElement('div', { key: 'head', style: { display: 'flex', gap: 6, alignItems: 'baseline', marginBottom: 4 } }, [
      createElement('div', { key: 'name', style: { flex: '1 1 auto', display: 'flex', flexDirection: 'column', gap: 1 } }, [
        createElement('span', { key: 'title', 'data-watt-group-title': group.key, style: { fontWeight: 600 } }, group.title),
        createElement('span', { key: 'path', style: { ...PATH_STYLE, wordBreak: 'break-all' } }, group.path),
      ]),
      createElement('button', {
        key: 'all',
        type: 'button',
        disabled: busy || unboundOf(group).length === 0,
        onClick: () => { setChosen(new Set([...chosen, ...unboundOf(group)])) },
      }, 'Select unbound'),
    ]),
    group.entries.map(entry => createElement('label', {
      key: entry.sessionId,
      'data-watt-session': entry.sessionId,
      style: { display: 'flex', gap: 6, alignItems: 'baseline', padding: '2px 0 2px 8px', borderLeft: '2px solid var(--dsw-alias-border-l1)' },
    }, [
      createElement('input', {
        key: 'check',
        type: 'checkbox',
        checked: entry.current === null && chosen.has(entry.sessionId),
        disabled: busy || entry.current !== null,
        onChange: (event: { target: { checked: boolean } }) => { toggle(entry.sessionId, event.target.checked) },
      }),
      // The session's own name (DSH's title projection); an untitled session falls
      // back to its id tail, which is the only thing that tells two apart then.
      createElement('span', {
        key: 'title',
        'data-watt-session-title': entry.title ?? '',
        style: { fontWeight: 500, maxWidth: 200, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
      }, entry.title ?? entry.sessionId.slice(-8)),
      createElement('span', { key: 'cwd', style: { ...PATH_STYLE, flex: '1 1 auto', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } },
        entry.cwd === null ? '(no directory)' : entry.cwd.split('/').filter(part => part !== '').pop() ?? entry.cwd),
      createElement('span', { key: 'when', style: { opacity: 0.75, whiteSpace: 'nowrap' } }, sinceText(entry.lastActivityAt, now)),
      entry.running ? createElement('span', { key: 'running', style: { opacity: 0.75 } }, 'running') : null,
      entry.current === null
        ? null
        : createElement('span', { key: 'bound', 'data-watt-session-bound': entry.current, style: { fontFamily: 'monospace' } }, `bound ${shortId(entry.current)}`),
      outcome[entry.sessionId] === undefined
        ? null
        : createElement('span', { key: 'outcome', 'data-watt-session-outcome': entry.sessionId, style: STALE_STYLE }, outcome[entry.sessionId] as string),
    ])),
  ]))

  // Chosen rows that a reload found bound are not submitted and not counted.
  const pendingIds = groups
    .flatMap(group => group.entries)
    .filter(entry => entry.current === null && chosen.has(entry.sessionId))
    .map(entry => entry.sessionId)
  return createElement('section', { style: { padding: 8, fontSize: 12 } }, [
    createElement('header', { key: 'head', style: { display: 'flex', gap: 6, alignItems: 'baseline', marginBottom: 8 } }, [
      createElement('span', { key: 'title', style: { flex: '1 1 auto', fontWeight: 600 } }, 'Recover sessions'),
      createElement('button', {
        key: 'bind',
        type: 'button',
        'data-watt-bind-batch': String(pendingIds.length),
        disabled: busy || pendingIds.length === 0,
        onClick: () => { void bind(pendingIds) },
      }, busy ? 'Working…' : `Create & select ${String(pendingIds.length)}`),
    ]),
    error === null ? null : createElement('p', { key: 'error', role: 'alert', style: { color: 'var(--dsw-alias-state-error-primary)' } }, error),
    groups.length === 0 ? createElement('p', { key: 'empty' }, 'No Watt Code session to recover') : null,
    ...rows,
  ])
}

function RuntimePanel(props: PanelProps): unknown {
  const [tab, setTab] = useState<'runtime' | 'services' | 'sessions'>('runtime')
  const [summaries, setSummaries] = useState<RuntimeSummary[]>([])
  const [error, setError] = useState<string | null>(null)
  const [logRuntime, setLogRuntime] = useState<string | null>(null)
  const [logSource, setLogSource] = useState<'runtime' | 'launcher'>('runtime')
  const [logFilter, setLogFilter] = useState('')
  const [records, setRecords] = useState<LogRecord[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [logError, setLogError] = useState<string | null>(null)
  const [now, setNow] = useState(Date.now())
  const [showDead, setShowDead] = useState(false)
  const [historyRuntime, setHistoryRuntime] = useState<RuntimeId | null>(null)
  const [history, setHistory] = useState<JobRecord[]>([])
  const [historyCursor, setHistoryCursor] = useState<string | null>(null)
  const [historyError, setHistoryError] = useState<string | null>(null)
  const [logJob, setLogJob] = useState<JobRecord | null>(null)
  const [jobLines, setJobLines] = useState<string[]>([])
  const [jobLogCursor, setJobLogCursor] = useState<string | null>(null)

  // Running jobs show their elapsed time; one tick a second is enough.
  useEffect(() => {
    const timer = setInterval(() => { setNow(Date.now()) }, 1000)
    return () => { clearInterval(timer) }
  }, [])

  const refresh = async (): Promise<void> => {
    try {
      const reply = await manage(props.remote, { v: 2, method: 'list' })
      if (reply.ok) {
        setSummaries(reply.value as RuntimeSummary[])
        setError(null)
      } else setError(`${reply.code}: ${reply.message}`)
    } catch (cause) {
      setError(String(cause))
    }
  }

  useEffect(() => {
    void refresh()
    return props.store.subscribe(() => { void refresh() })
  }, [])

  // Job lists change without any selection changing: list again on each item
  // (the first one comes on subscribing). A broken stream is watched again.
  useEffect(() => {
    let stopped = false
    const isStopped = (): boolean => stopped
    let current: AbortController | undefined
    const run = async (): Promise<void> => {
      while (!isStopped()) {
        current = new AbortController()
        try {
          for await (const _ of props.remote.wattCodeRuntime.watchJobs(current.signal)) await refresh()
        } catch {
          // Fall through to watch again.
        }
        if (isStopped()) break
        await new Promise(resolve => setTimeout(resolve, 1000))
      }
    }
    void run()
    return () => { stopped = true; current?.abort() }
  }, [])

  // The runtime set changes on its own stream now; a session's selection event
  // is that session's business (R7, AC-5).
  useEffect(() => {
    let stopped = false
    const isStopped = (): boolean => stopped
    let current: AbortController | undefined
    const run = async (): Promise<void> => {
      while (!isStopped()) {
        current = new AbortController()
        try {
          for await (const _ of props.remote.wattCodeRuntime.watchRuntimes(current.signal)) await refresh()
        } catch {
          // Fall through to watch again.
        }
        if (isStopped()) break
        await new Promise(resolve => setTimeout(resolve, 1000))
      }
    }
    void run()
    return () => { stopped = true; current?.abort() }
  }, [])

  // A call the model cancelled ends without an event: while one is shown,
  // list again every second so its row leaves by itself.
  const cancelling = summaries.some(summary => summary.jobs.some(job => job.kind === 'call' && job.cancelling))
  useEffect(() => {
    if (!cancelling) return
    const timer = setInterval(() => { void refresh() }, CANCELLING_RELIST_MS)
    return () => { clearInterval(timer) }
  }, [cancelling])

  const create = async (): Promise<void> => {
    try {
      setError(await createRuntime(props.remote, props.sessionId, props.store) ?? null)
      await refresh()
    } catch (cause) {
      setError(String(cause))
    }
  }

  const select = async (summary: RuntimeSummary): Promise<void> => {
    try {
      const current = summaries.find(item => item.sessionId === props.sessionId && item.state === 'in-use')?.id ?? null
      setError(await selectRuntime(props.remote, props.store, props.sessionId, summary.id, current) ?? null)
      await refresh()
    } catch (cause) {
      setError(String(cause))
    }
  }

  const stop = async (runtimeId: RuntimeId): Promise<void> => {
    try {
      const reply = await manage(props.remote, { v: 2, method: 'stop', runtimeId })
      setError(errorText(reply) ?? null)
      await props.store.refresh(props.sessionId, props.remote)
      await refresh()
    } catch (cause) {
      setError(String(cause))
    }
  }

  const stopJob = async (runtimeId: RuntimeId, jobId: JobId): Promise<void> => {
    try {
      const reply = await manage(props.remote, { v: 2, method: 'stopJob', runtimeId, jobId })
      setError(errorText(reply) ?? null)
      await refresh()
    } catch (cause) {
      setError(String(cause))
    }
  }

  const loadHistory = async (runtimeId: RuntimeId, append: boolean, next: string | null): Promise<void> => {
    try {
      const reply = await manage(props.remote, { v: 2, method: 'jobHistory', runtimeId, cursor: next })
      if (!reply.ok) {
        setHistoryError(`${reply.code}: ${reply.message}`)
        return
      }
      const page = reply.value as JobHistoryPage
      setHistoryError(null)
      setHistory(append ? [...history, ...page.jobs] : page.jobs)
      setHistoryCursor(page.nextCursor)
    } catch (cause) {
      setHistoryError(String(cause))
    }
  }

  const loadJobLog = async (runtimeId: RuntimeId, job: JobRecord, append: boolean, next: string | null): Promise<void> => {
    try {
      const reply = await manage(props.remote, { v: 2, method: 'jobLog', runtimeId, jobId: job.id, cursor: next })
      if (!reply.ok) {
        setHistoryError(`${reply.code}: ${reply.message}`)
        return
      }
      const page = reply.value as JobLogPage
      setHistoryError(null)
      setLogJob(job)
      setJobLines(append ? [...jobLines, ...page.lines] : page.lines)
      setJobLogCursor(page.nextCursor)
    } catch (cause) {
      setHistoryError(String(cause))
    }
  }

  const openHistory = (runtimeId: RuntimeId): void => {
    setHistoryRuntime(runtimeId)
    setLogJob(null)
    setJobLines([])
    void loadHistory(runtimeId, false, null)
  }

  const loadLogs = async (append: boolean, next: string | null): Promise<void> => {
    if (logRuntime === null) return
    const query = logFilter.includes('/')
      ? { ref: logFilter, cursor: next }
      : { runtimeId: logRuntime as RuntimeId, source: logSource, executionId: logFilter === '' ? null : logFilter as never, cursor: next }
    try {
      const reply = await manage(props.remote, { v: 2, method: 'logs', query })
      if (!reply.ok) {
        setLogError(`${reply.code}: ${reply.message}`)
        return
      }
      const page = reply.value as LogPage
      setLogError(null)
      setRecords(append ? [...records, ...page.records] : page.records)
      setCursor(page.nextCursor)
    } catch (cause) {
      setLogError(String(cause))
    }
  }

  const deadCount = summaries.filter(summary => summary.state === 'dead').length
  const visible = showDead ? summaries : summaries.filter(summary => summary.state !== 'dead')
  const rows = visible.map(summary => createElement('div', {
    key: summary.id,
    'data-watt-runtime-row': summary.id,
    style: { padding: '6px 8px', borderBottom: '1px solid var(--dsw-alias-border-l1)' },
  }, [
    createElement('div', { key: 'line', style: { fontSize: 12, marginBottom: 4 } }, summaryLine(summary)),
    summary.permissionChanged === null ? null : createElement('div', { key: 'permission', style: { marginBottom: 4 } },
      createElement('span', { 'data-watt-permission-changed': summary.id, 'style': STALE_STYLE }, permissionText(summary.permissionChanged, summary.sandbox))),
    summary.staleServices.length === 0 ? null : createElement('div', { key: 'stale', style: { marginBottom: 4 } },
      createElement('span', { 'data-watt-stale': summary.id, 'style': STALE_STYLE }, staleText(summary.staleServices))),
    createElement('div', { key: 'actions', style: { display: 'flex', gap: 6, flexWrap: 'wrap' } }, [
      createElement('button', { key: 'logs', type: 'button', onClick: () => { setLogRuntime(summary.id); setRecords([]); setCursor(null); setLogFilter('') } }, 'Logs'),
      createElement('button', { key: 'history', type: 'button', onClick: () => { openHistory(summary.id) } }, 'Jobs'),
      summary.state === 'new'
        ? createElement('button', { key: 'select', type: 'button', onClick: () => { void select(summary) } }, 'Select')
        : null,
      summary.state !== 'dead'
        ? createElement('button', { key: 'stop', type: 'button', onClick: () => { void stop(summary.id) } }, 'Stop')
        : null,
    ]),
    summary.state === 'dead' ? null : createElement('div', { key: 'log-path', style: PATH_STYLE }, `commands log ${summary.commandsLogPath}`),
    summary.jobs.length === 0 ? null : createElement('div', { key: 'jobs', style: { marginTop: 6 } }, summary.jobs.map(job =>
      createElement('div', { key: job.id, style: { padding: '4px 0 4px 8px', borderLeft: '2px solid var(--dsw-alias-border-l1)', marginBottom: 4 } }, [
        createElement('div', { key: 'line', style: { display: 'flex', gap: 8, alignItems: 'baseline' } }, [
          createElement('span', { key: 'purpose', style: { fontWeight: 600 } }, job.purpose),
          createElement('span', { key: 'args', style: { fontFamily: 'monospace', opacity: 0.8, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: '1 1 auto' } }, job.args.slice(0, 80)),
          createElement('span', { key: 'elapsed', style: { fontFamily: 'monospace' } }, elapsed(job.startedAt, now)),
          job.kind === 'call' && job.cancelling
            ? createElement('span', { key: 'cancelling', style: { opacity: 0.75 } }, 'Cancelling')
            : createElement('button', { key: 'stop', type: 'button', onClick: () => { void stopJob(summary.id, job.id) } }, 'Stop'),
        ]),
        job.kind === 'command' ? createElement('div', { key: 'stdout', style: PATH_STYLE }, `stdout ${job.stdoutPath}`) : null,
        job.kind === 'command' ? createElement('div', { key: 'stderr', style: PATH_STYLE }, `stderr ${job.stderrPath}`) : null,
      ]))),
  ]))

  const historyView = historyRuntime === null ? null : createElement('section', { key: 'history', style: { marginTop: 12 } }, [
    createElement('div', { key: 'title', style: { display: 'flex', justifyContent: 'space-between', alignItems: 'baseline' } }, [
      createElement('h4', { key: 'h', style: { margin: '0 0 6px' } }, `Jobs ${historyRuntime.slice(4, 12)}`),
      createElement('button', { key: 'close', type: 'button', onClick: () => { setHistoryRuntime(null); setLogJob(null) } }, 'Close'),
    ]),
    historyError === null ? null : createElement('p', { key: 'error', role: 'alert', style: { color: 'var(--dsw-alias-state-error-primary)' } }, historyError),
    history.length === 0 ? createElement('p', { key: 'empty' }, 'No background jobs recorded') : null,
    createElement('div', { key: 'jobs', style: { maxHeight: 240, overflow: 'auto' } }, history.map(job =>
      createElement('div', {
        key: job.id,
        style: { padding: '4px 0', borderBottom: '1px solid var(--dsw-alias-border-l1)', background: logJob?.id === job.id ? 'var(--dsw-alias-bg-l2, rgba(127,127,127,0.12))' : undefined },
      }, [
        createElement('div', { key: 'line', style: { display: 'flex', gap: 8, alignItems: 'baseline' } }, [
          createElement('span', { key: 'status', style: { fontFamily: 'monospace', whiteSpace: 'nowrap' } }, jobStatus(job, summaries.find(item => item.id === historyRuntime)?.state)),
          createElement('span', { key: 'purpose', style: { fontWeight: 600 } }, job.purpose),
          createElement('span', { key: 'args', style: { fontFamily: 'monospace', opacity: 0.8, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: '1 1 auto' } }, job.args.slice(0, 80)),
          createElement('button', { key: 'log', type: 'button', onClick: () => { void loadJobLog(historyRuntime, job, false, null) } }, 'Log'),
        ]),
        createElement('div', { key: 'times', style: PATH_STYLE }, `${job.startedAt} → ${job.endedAt ?? '—'}  ${job.id}`),
      ]))),
    historyCursor === null ? null : createElement('button', { key: 'more', type: 'button', onClick: () => { void loadHistory(historyRuntime, true, historyCursor) } }, 'More jobs'),
    logJob === null ? null : createElement('div', { key: 'job-log', style: { marginTop: 8 } }, [
      createElement('div', { key: 'title', style: { fontWeight: 600, marginBottom: 4 } }, `Job log: ${logJob.purpose}`),
      createElement('div', { key: 'lines', style: { fontSize: 11, fontFamily: 'monospace', whiteSpace: 'pre-wrap', maxHeight: 320, overflow: 'auto', userSelect: 'text' } },
        jobLines.length === 0 ? '(commands.log has no lines for this job; they may have been rotated out)' : jobLines.map((line, index) => createElement('div', { key: String(index) }, line))),
      jobLogCursor === null ? null : createElement('button', { key: 'more', type: 'button', onClick: () => { void loadJobLog(historyRuntime, logJob, true, jobLogCursor) } }, 'More log'),
    ]),
  ])

  const logView = logRuntime === null ? null : createElement('section', { style: { marginTop: 12 } }, [
    createElement('h4', { key: 'title', style: { margin: '0 0 6px' } }, `Logs ${logRuntime.slice(4, 12)}`),
    createElement('div', { key: 'controls', style: { display: 'flex', gap: 6, marginBottom: 6, flexWrap: 'wrap' } }, [
      createElement('select', {
        key: 'source',
        value: logSource,
        onChange: (event: { target: { value: string } }) => { setLogSource(event.target.value === 'launcher' ? 'launcher' : 'runtime') },
      }, [createElement('option', { key: 'r', value: 'runtime' }, 'runtime'), createElement('option', { key: 'l', value: 'launcher' }, 'launcher')]),
      createElement('input', {
        key: 'filter',
        placeholder: 'execution id or ref (12345678/ex1_…)',
        value: logFilter,
        onChange: (event: { target: { value: string } }) => { setLogFilter(event.target.value) },
        style: { flex: '1 1 200px' },
      }),
      createElement('button', { key: 'load', type: 'button', onClick: () => { void loadLogs(false, null) } }, 'Search'),
    ]),
    logError === null ? null : createElement('p', { key: 'error', role: 'alert', style: { color: 'var(--dsw-alias-state-error-primary)' } }, logError),
    createElement('div', { key: 'records', style: { fontSize: 11, fontFamily: 'monospace', whiteSpace: 'pre-wrap', maxHeight: 320, overflow: 'auto' } },
      records.map((record, index) => createElement('div', { key: `${record.time}-${String(index)}` },
        `${record.time} ${record.executionId ?? '-'} ${record.kind}: ${record.text}`))),
    cursor === null ? null : createElement('button', { key: 'more', type: 'button', onClick: () => { void loadLogs(true, cursor) } }, 'More'),
  ])

  const tabs = createElement('div', { key: 'tabs', role: 'tablist', style: { display: 'flex', gap: 6, marginBottom: 8 } },
    ([['runtime', 'Runtime'], ['sessions', 'Recover'], ['services', 'Services']] as const).map(([id, label]) => createElement('button', {
      'key': id,
      'type': 'button',
      'role': 'tab',
      'aria-selected': tab === id,
      'style': { fontWeight: tab === id ? 700 : 400, borderBottom: tab === id ? '2px solid currentColor' : '2px solid transparent' },
      'onClick': () => { setTab(id) },
    }, label)))
  if (tab === 'sessions') {
    return createElement('section', { style: { padding: 8, fontSize: 12 } }, [
      tabs,
      createElement(SessionsView, { key: 'sessions', ...props }),
    ])
  }
  if (tab === 'services') {
    return createElement('section', { style: { padding: 8, fontSize: 12 } }, [
      tabs,
      createElement(ServicesView, { key: 'services', ...props }),
    ])
  }

  return createElement('section', { style: { padding: 8, fontSize: 12 } }, [
    tabs,
    createElement('header', { key: 'header', style: { display: 'flex', justifyContent: 'space-between', gap: 6, marginBottom: 8 } }, [
      createElement('strong', { key: 'title' }, 'Watt runtime'),
      createElement('div', { key: 'actions', style: { display: 'flex', gap: 6 } }, [
        createElement('button', { key: 'create', type: 'button', onClick: () => { void create() } }, 'New'),
        createElement('button', { key: 'refresh', type: 'button', onClick: () => { void refresh() } }, 'Refresh'),
      ]),
    ]),
    error === null ? null : createElement('p', { key: 'error', role: 'alert', style: { color: 'var(--dsw-alias-state-error-primary)' } }, error),
    createElement('label', { key: 'filter', style: { display: 'flex', gap: 4, alignItems: 'center', marginBottom: 6 } }, [
      createElement('input', { key: 'box', type: 'checkbox', checked: showDead, onChange: () => { setShowDead(!showDead) } }),
      `Show dead (${String(deadCount)})`,
    ]),
    // A fixed-height list keeps the history and log views below in sight.
    rows.length === 0
      ? createElement('p', { key: 'empty' }, showDead || deadCount === 0 ? 'No runtimes' : 'No live runtimes')
      : createElement('div', { key: 'rows', style: { maxHeight: 300, overflow: 'auto', borderTop: '1px solid var(--dsw-alias-border-l1)' } }, rows),
    historyView,
    logView,
  ])
}

function kb(bytes: number): string {
  return `${String(bytes / 1024)}KB`
}

/** One adjustable value of the parameter popover. */
interface ParamField {
  key: 'showMaxBytes' | 'resultMaxBytes'
  label: string
  /** The choices offered for the current settings. */
  choices: (limits: OutputLimits) => readonly number[]
}

/** A titled group of fields; later features add their own groups. */
interface ParamGroup {
  title: string
  fields: readonly ParamField[]
}

const PARAM_GROUPS: readonly ParamGroup[] = [{
  title: 'Output',
  fields: [
    { key: 'showMaxBytes', label: 'One show_to_llm message', choices: () => OUTPUT_LIMIT_CHOICES },
    // The result limit never offers less than the per-message limit.
    { key: 'resultMaxBytes', label: 'One execute_code result', choices: limits => OUTPUT_LIMIT_CHOICES.filter(choice => choice >= limits.showMaxBytes) },
  ],
}]

const PARAMS_TITLE = 'Watt Code settings (global)'

/** Stops a React event from bubbling through the portal into the composer. */
const stop = (event: { stopPropagation(): void }): void => { event.stopPropagation() }

/** Blur the focused element when it is inside `container`. */
function blurFocusedIn(container: unknown): void {
  const focused = document.activeElement as { blur?: () => void } | null
  const box = container as { contains?: (node: unknown) => boolean } | null
  if (focused !== null && box?.contains?.(focused) === true) focused.blur?.()
}

/**
 * Gear beside the runtime dropdown. It toggles the parameter popover, which is
 * portaled to the body and anchored above the gear. The popover closes only on
 * a pointerdown outside it and the gear, on Escape, or on a second gear click.
 */
function ParamsButton(props: { remote: RuntimeClient, sessionId: string }): unknown {
  const [open, setOpen] = useState(false)
  // Held here, not in the popover, so a reopen shows the last values at once
  // instead of a loading line that then grows into the form.
  const [limits, setLimits] = useState<OutputLimits | null>(null)
  const [error, setError] = useState<string | null>(null)
  const root = useRef<unknown>(null)
  const panel = useRef<unknown>(null)
  const anchor = `--watt-params-${useId().replaceAll(':', '')}`
  // The outside pointerdown closes the popover before focus leaves it, so the
  // focused input would never blur and its blur save would never run: blur it
  // first. Escape and the gear keep their own paths.
  const closeOutside = (next: boolean): void => {
    if (!next) blurFocusedIn(panel.current)
    setOpen(next)
  }
  useDismissOnOutsidePointer(root, open, closeOutside, panel)

  const onKeyDown = (event: EventLike): void => {
    if (event.key !== 'Escape' || !open) return
    event.preventDefault()
    event.stopPropagation()
    setOpen(false)
  }

  return createElement('span', { ref: root, style: { display: 'inline-flex' } }, [
    createElement('button', {
      key: 'gear',
      type: 'button',
      title: PARAMS_TITLE,
      'aria-label': PARAMS_TITLE,
      'aria-haspopup': 'dialog',
      'aria-expanded': open,
      'data-watt-params-button': '',
      style: {
        anchorName: anchor,
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
        width: 24,
        height: 24,
        padding: 0,
        border: 0,
        borderRadius: 6,
        background: open ? 'var(--dsw-alias-bg-hover, rgba(127,127,127,.15))' : 'transparent',
        color: 'var(--dsw-alias-label-secondary)',
        cursor: 'pointer',
      },
      onClick: () => { setOpen(!open) },
      onKeyDown,
    }, createElement(IconSettingsOutlineRegular, { size: 14 })),
    open
      ? createPortal(createElement(ParamsPopover, { key: 'popover', remote: props.remote, sessionId: props.sessionId, anchor, panel, onKeyDown, limits, setLimits, error, setError }), document.body)
      : null,
  ])
}

interface ParamsPopoverProps {
  remote: RuntimeClient
  sessionId: string
  anchor: string
  panel: unknown
  onKeyDown: (event: EventLike) => void
  limits: OutputLimits | null
  setLimits: (limits: OutputLimits) => void
  error: string | null
  setError: (error: string | null) => void
}

/**
 * The popover body. It reads the settings once when it opens (showing the
 * values from the last opening meanwhile) and never reloads while open; a
 * change is stored at once and a failed store shows the error and puts the old
 * value back. A damaged stored record shows as an error while the dropdowns
 * stay usable, so a new choice replaces it.
 */
function ParamsPopover(props: ParamsPopoverProps): unknown {
  const { limits, setLimits, error, setError } = props

  useEffect(() => {
    void manage(props.remote, { v: 2, method: 'getLimits' }).then((reply) => {
      setLimits(reply.ok ? reply.value as OutputLimits : DEFAULT_OUTPUT_LIMITS)
      setError(errorText(reply) ?? null)
    }, (cause: unknown) => { setLimits(DEFAULT_OUTPUT_LIMITS); setError(String(cause)) })
  }, [])

  // The popover sits at the end of the body, out of the composer's tab order,
  // so opening it moves focus to its first control (once there is one).
  const ready = limits !== null
  useEffect(() => {
    if (!ready) return
    const first = (props.panel as { current: HTMLElementLike | null }).current?.querySelector('select')
    ;(first as { focus(): void } | null | undefined)?.focus()
  }, [ready])

  const store = async (previous: OutputLimits, next: OutputLimits): Promise<void> => {
    setLimits(next)
    try {
      const reply = await manage(props.remote, { v: 2, method: 'setLimits', limits: next })
      if (reply.ok) {
        setLimits(reply.value as OutputLimits)
        setError(null)
        return
      }
      setError(errorText(reply) ?? null)
    } catch (cause) {
      setError(String(cause))
    }
    setLimits(previous)
  }

  const choose = (current: OutputLimits, field: ParamField['key'], value: number): void => {
    // Raising the per-message limit past the result limit pulls the result limit up with it.
    const next = field === 'showMaxBytes'
      ? { v: 1 as const, showMaxBytes: value, resultMaxBytes: Math.max(value, current.resultMaxBytes) }
      : { v: 1 as const, showMaxBytes: current.showMaxBytes, resultMaxBytes: value }
    void store(current, next)
  }

  const row = (current: OutputLimits, field: ParamField): unknown =>
    createElement('label', { key: field.key, style: { display: 'flex', gap: 12, alignItems: 'center', justifyContent: 'space-between', padding: '4px 0' } }, [
      createElement('span', { key: 'label' }, field.label),
      createElement('select', {
        key: 'select',
        'data-watt-param': field.key,
        value: String(current[field.key]),
        onChange: (event: { target: { value: string } }) => { choose(current, field.key, Number(event.target.value)) },
      }, field.choices(current).map(choice => createElement('option', { key: String(choice), value: String(choice) }, kb(choice)))),
    ])

  const body = limits === null
    ? [createElement('p', { key: 'loading', style: { margin: 0, color: 'var(--dsw-alias-label-tertiary)' } }, 'Loading…')]
    : PARAM_GROUPS.map(group => createElement('section', { key: group.title }, [
      createElement('div', { key: 'title', style: { fontWeight: 600, margin: '4px 0' } }, group.title),
      ...group.fields.map(field => row(limits, field)),
    ]))

  // Keys, clicks and pointer events stop here: React bubbles portal events
  // through the component tree, so an Enter in the popover would otherwise
  // reach the composer and send the draft.
  return createElement('div', {
    ref: props.panel,
    role: 'dialog',
    'aria-label': PARAMS_TITLE,
    'data-watt-params-popover': '',
    onKeyDown: (event: EventLike) => { props.onKeyDown(event); event.stopPropagation() },
    onKeyUp: stop,
    onKeyPress: stop,
    onClick: stop,
    onMouseDown: stop,
    onPointerDown: stop,
    style: {
      position: 'fixed',
      positionAnchor: props.anchor,
      left: 'anchor(left)',
      bottom: 'calc(anchor(top) + 8px)',
      zIndex: 1100,
      minWidth: 280,
      padding: '8px 12px',
      boxSizing: 'border-box',
      borderRadius: 12,
      fontSize: 12,
      background: 'var(--dsw-specific-menu)',
      backdropFilter: 'var(--dsw-menu-backdrop-filter)',
      boxShadow: 'var(--dsw-elevation-prominent)',
      color: 'var(--dsw-alias-label-primary)',
    },
  }, [
    createElement('div', { key: 'heading', style: { color: 'var(--dsw-alias-label-tertiary)', marginBottom: 4 } }, PARAMS_TITLE),
    error === null ? null : createElement('p', { key: 'error', role: 'alert', style: { margin: '4px 0', color: 'var(--dsw-alias-state-error-primary)' } }, error),
    ...body,
    createElement(SwapGroup, { key: 'swap', remote: props.remote, sessionId: props.sessionId }),
  ])
}

const SWAP_FIELDS: readonly { key: SwapField, label: string, min: string, max: string, step: string, invalid: string }[] = [
  { key: 'highPercent', label: 'High watermark %', min: '0.1', max: '99.9', step: 'any', invalid: 'Enter a number from 0.1 to 99.9, above the low watermark' },
  { key: 'lowPercent', label: 'Low watermark %', min: '0.1', max: '99.9', step: 'any', invalid: 'Enter a number from 0.1 to 99.9, below the high watermark' },
  { key: 'keepCycles', label: 'Recent cycles to keep', min: '1', max: '1000', step: '1', invalid: 'Enter a whole number from 1 to 1000' },
]

function draftsOf(settings: SwapSettings): Record<SwapField, string> {
  return { highPercent: String(settings.highPercent), lowPercent: String(settings.lowPercent), keepCycles: String(settings.keepCycles) }
}

/**
 * The swap-out group of the parameter popover: three number inputs. A value is
 * stored when its input loses focus or on Enter; one that fails the same check
 * the host applies (parseSwapSettings) is not stored: the old value comes back
 * and the row says why. Saves go through one queue (createSwapSaver), so an
 * edit to one field never overwrites another field's edit, and settling one
 * field leaves the other inputs as the user has them, and leaves its own input
 * alone when the user typed on while the save was under way. Beside each
 * watermark is its size in tokens for this session's model window, or a dash
 * while the window is unknown. When the settings could not be read there is
 * nothing confirmed to build a save on, so the group shows the reason and no
 * inputs; opening the popover again reads again.
 */
/**
 * The swap-setting saves still under way. A save started as the popover closes
 * outlives it; the next popover reads the settings only after these settle, so
 * a quick reopen shows the value just typed, not the one before it.
 */
let swapSaves: Promise<unknown> = Promise.resolve()

function SwapGroup(props: { remote: RuntimeClient, sessionId: string }): unknown {
  const [stored, setStored] = useState<SwapSettingsReply | null>(null)
  const [drafts, setDrafts] = useState<Record<SwapField, string>>(draftsOf(DEFAULT_SWAP_SETTINGS))
  const [rowError, setRowError] = useState<{ field: SwapField, text: string } | null>(null)
  const [readError, setReadError] = useState<string | null>(null)
  const saver = useRef<SwapSaver | null>(null)

  useEffect(() => {
    const loaded = (value: SwapSettingsReply): void => {
      saver.current = createSwapSaver(value.settings, async (settings) => {
        const reply = await manage(props.remote, { v: 2, method: 'setSwapSettings', settings })
        return reply.ok
          ? { ok: true, settings: (reply.value as SwapSettingsReply).settings }
          : { ok: false, invalid: reply.code === 'BAD_REQUEST', message: errorText(reply) ?? '' }
      })
      setStored(value)
      setDrafts(draftsOf(value.settings))
    }
    const unread = (reason: string): void => { setReadError(`Could not read the swap-out settings; reopen this popover to read them again. ${reason}`) }
    void swapSaves.then(() => manage(props.remote, { v: 2, method: 'getSwapSettings', sessionId: props.sessionId })).then((reply) => {
      if (reply.ok) loaded(reply.value as SwapSettingsReply)
      else unread(errorText(reply) ?? '')
    }, (cause: unknown) => { unread(String(cause)) })
  }, [])

  if (readError !== null) {
    return createElement('section', { 'data-watt-swap-group': '' }, [
      createElement('div', { key: 'title', style: { fontWeight: 600, margin: '8px 0 4px' } }, 'Swap-out'),
      createElement('p', { key: 'error', role: 'alert', 'data-watt-swap-unread': '', style: { margin: '4px 0', color: 'var(--dsw-alias-state-error-primary)' } }, readError),
    ])
  }
  if (stored === null) return null

  const commit = async (field: typeof SWAP_FIELDS[number]): Promise<void> => {
    if (saver.current === null) return
    const submitted = drafts[field.key]
    const draft = submitted.trim()
    const saving = saver.current.save(field.key, draft === '' ? Number.NaN : Number(draft))
    swapSaves = Promise.all([swapSaves, saving])
    const outcome = await saving
    // Only this field's input is settled, and only if it still holds what was
    // submitted: the other inputs and anything typed since stay as they are.
    setDrafts(previous => previous[field.key] === submitted ? { ...previous, [field.key]: String(outcome.settings[field.key]) } : previous)
    if (outcome.kind === 'invalid' || outcome.kind === 'failed') {
      setRowError({ field: field.key, text: outcome.kind === 'failed' && outcome.message !== '' ? outcome.message : field.invalid })
      return
    }
    setStored(previous => previous === null ? previous : { settings: outcome.settings, contextWindow: previous.contextWindow, error: null })
    setRowError(previous => previous?.field === field.key ? null : previous)
  }

  const tokens = (field: SwapField): string | null => {
    if (field === 'keepCycles') return null
    const percent = Number(drafts[field])
    if (stored.contextWindow === null || !Number.isFinite(percent)) return '—'
    return `≈ ${Math.round(percent / 100 * stored.contextWindow).toLocaleString('en-US')} tokens`
  }

  return createElement('section', { 'data-watt-swap-group': '' }, [
    createElement('div', { key: 'title', style: { fontWeight: 600, margin: '8px 0 4px' } }, 'Swap-out'),
    stored.error === null || stored.error === '' ? null : createElement('p', { key: 'error', role: 'alert', style: { margin: '4px 0', color: 'var(--dsw-alias-state-error-primary)' } }, stored.error),
    ...SWAP_FIELDS.flatMap(field => [
      createElement('label', { key: field.key, style: { display: 'flex', gap: 8, alignItems: 'center', justifyContent: 'space-between', padding: '4px 0' } }, [
        createElement('span', { key: 'label' }, field.label),
        createElement('span', { key: 'value', style: { display: 'inline-flex', gap: 8, alignItems: 'center' } }, [
          tokens(field.key) === null ? null : createElement('span', { key: 'tokens', 'data-watt-swap-tokens': field.key, style: { color: 'var(--dsw-alias-label-tertiary)' } }, tokens(field.key)),
          createElement('input', {
            key: 'input',
            type: 'number',
            min: field.min,
            max: field.max,
            step: field.step,
            'data-watt-swap': field.key,
            value: drafts[field.key],
            style: { width: 72 },
            onChange: (event: { target: { value: string } }) => { setDrafts({ ...drafts, [field.key]: event.target.value }) },
            onBlur: () => { void commit(field) },
            onKeyDown: (event: EventLike) => {
              if (event.key !== 'Enter') return
              event.preventDefault()
              void commit(field)
            },
          }),
        ]),
      ]),
      rowError?.field === field.key
        ? createElement('p', { key: `${field.key}-error`, role: 'alert', 'data-watt-swap-error': field.key, style: { margin: '0 0 4px', color: 'var(--dsw-alias-state-error-primary)' } }, rowError.text)
        : null,
    ]),
  ])
}

/**
 * Composer dropdown, in every session (the profile holds only Watt Code
 * presets). Lists only `new` runtimes, cannot create, and locks sending while
 * the session has no usable selection.
 */
function RuntimeInput(props: InputProps): unknown {
  return createElement(RuntimeSelect, props as unknown as Record<string, unknown>)
}

function RuntimeSelect(props: InputProps): unknown {
  const [view, setView] = useState<SelectionState>(props.store.state(props.sessionId))
  const [error, setError] = useState<string | null>(null)
  const [anchor, setAnchor] = useState<HTMLElementLike | null>(null)

  useEffect(() => {
    const unsubscribe = props.store.subscribe(() => { setView(props.store.state(props.sessionId)) })
    let stopped = false
    const isStopped = (): boolean => stopped
    let current: AbortController | undefined
    // The stream yields a ready item, then one per selection or runtime change.
    // A broken stream (host gone) locks sending until a fresh list after reconnect.
    const run = async (): Promise<void> => {
      while (!isStopped()) {
        current = new AbortController()
        try {
          for await (const change of props.remote.wattCodeRuntime.watchSelection(props.sessionId, current.signal)) {
            if (change.sessionId === props.sessionId) props.store.markUnknown(props.sessionId)
            await props.store.refresh(props.sessionId, props.remote).catch(() => undefined)
          }
        } catch {
          // Fall through to lock and resubscribe.
        }
        if (isStopped()) break
        props.store.markUnknown(props.sessionId)
        await new Promise(resolve => setTimeout(resolve, 1000))
      }
    }
    void run()
    return () => { stopped = true; current?.abort(); unsubscribe() }
  }, [])

  // The runtime set changes without this session's selection changing (another
  // window adds a service, stops a runtime, or the session's permission changed):
  // re-read so the reminder appears. Not a selection event, so nothing locks here.
  useEffect(() => {
    let stopped = false
    const isStopped = (): boolean => stopped
    let current: AbortController | undefined
    const run = async (): Promise<void> => {
      while (!isStopped()) {
        current = new AbortController()
        try {
          for await (const _ of props.remote.wattCodeRuntime.watchRuntimes(current.signal)) {
            await props.store.refresh(props.sessionId, props.remote).catch(() => undefined)
          }
        } catch {
          // Fall through to watch again.
        }
        if (isStopped()) break
        await new Promise(resolve => setTimeout(resolve, 1000))
      }
    }
    void run()
    return () => { stopped = true; current?.abort() }
  }, [])

  const unselected = !(view.known && view.current !== null)
  // R5: a permission mismatch takes the same lock as having no runtime.
  const locked = unselected || view.permission !== null
  useEffect(() => {
    if (!locked || anchor === null) return undefined
    return lockSending(anchor)
  }, [locked, anchor])

  const notices = composerNotices(view)
  const hasNotices = notices.length > 0
  const [noticeHost, setNoticeHost] = useState<NoticeHost | null>(null)
  // DSH has no slot inside the composer card above the editor, so the host
  // element is put there directly; it exists only while there is a notice.
  useEffect(() => {
    const card = hasNotices ? anchor?.closest('[data-composer-card]') as { prepend(node: NoticeHost): void } | null | undefined : null
    if (card === null || card === undefined) return undefined
    const host = (document as unknown as { createElement(tag: string): NoticeHost }).createElement('div')
    host.setAttribute('data-watt-notices', '')
    host.style.cssText = 'display:flex;flex-direction:column;align-items:flex-start;gap:4px;padding:0 12px;font-size:12px'
    card.prepend(host)
    setNoticeHost(host)
    return () => { host.remove(); setNoticeHost(null) }
  }, [hasNotices, anchor])

  /** The session's own entry point: one button to create and select, no dropdown (R5). */
  const [binding, setBinding] = useState(false)
  const createAndSelect = async (): Promise<void> => {
    setBinding(true)
    try {
      setError((await bindSession(props.remote, props.store, props.sessionId)).error ?? null)
    } catch (cause) {
      setError(String(cause))
    }
    setBinding(false)
  }

  /**
   * The unlink button: stopping loses the variables, so it asks first and does
   * nothing at all when the person cancels (R5–R6). Manual selection of a
   * spare runtime stays in the panel.
   */
  const unlink = async (): Promise<void> => {
    const runtimeId = view.current
    if (runtimeId === null || !confirm(STOP_CONFIRM)) return
    try {
      const reply = await manage(props.remote, { v: 2, method: 'stop', runtimeId })
      setError(errorText(reply) ?? null)
      await props.store.refresh(props.sessionId, props.remote)
    } catch (cause) {
      setError(String(cause))
    }
  }

  const entry = view.current === null
    ? createElement('button', {
      key: 'create',
      type: 'button',
      'data-watt-runtime-create': binding ? 'busy' : 'ready',
      'disabled': binding,
      'style': {
        ...ICON_BUTTON_STYLE,
        width: 'auto',
        gap: 4,
        padding: '0 8px',
        font: 'inherit',
        border: '1px solid var(--dsw-alias-border-l1)',
        color: 'var(--dsw-alias-label-primary)',
        opacity: binding ? 0.6 : 1,
      },
      onClick: () => { void createAndSelect() },
    }, binding ? 'Creating…' : 'Create & select')
    : createElement('span', { key: 'bound', 'data-watt-runtime-bound': view.current, style: { display: 'inline-flex', gap: 4, alignItems: 'center' } }, [
      createElement('span', { key: 'id', style: { fontFamily: 'monospace' } }, `runtime ${shortId(view.current)}`),
      createElement('button', {
        key: 'unlink',
        type: 'button',
        'data-watt-runtime-unlink': view.current,
        'aria-label': 'Unlink: stop this runtime and discard its variables',
        'title': STOP_CONFIRM,
        'style': ICON_BUTTON_STYLE,
        onClick: () => { void unlink() },
      }, brokenLinkGlyph()),
    ])
  return createElement('span', {
    ref: setAnchor,
    'data-watt-runtime-select': locked ? 'locked' : 'ready',
    style: { display: 'inline-flex', gap: 6, alignItems: 'center', fontSize: 12 },
  }, [
    entry,
    createElement(ParamsButton, { key: 'params', remote: props.remote, sessionId: props.sessionId }),
    // The notices go to the top of the composer card, one per line: the tool row is too narrow for a sentence.
    noticeHost === null ? null : createPortal(notices.map(([key, text]) => createElement('span', {
      key,
      'data-watt-notice': key,
      ...(key === 'permission' && view.current !== null ? { 'data-watt-permission-changed': view.current } : {}),
      'style': STALE_STYLE,
    }, text)), noticeHost),
    error === null ? null : createElement('span', {
      key: 'error',
      role: 'alert',
      style: { color: 'var(--dsw-alias-state-error-primary)', maxWidth: 240 },
    }, error),
  ])
}

/** The element put at the top of the composer card for the notices. */
interface NoticeHost {
  setAttribute(name: string, value: string): void
  style: { cssText: string }
  remove(): void
}

/** The DOM surface this module touches; the package's type face has no DOM lib guarantee. */
interface HTMLElementLike {
  closest(selector: string): HTMLElementLike | null
  querySelector(selector: string): unknown
  addEventListener(type: string, listener: (event: EventLike) => void, capture: boolean): void
  removeEventListener(type: string, listener: (event: EventLike) => void, capture: boolean): void
}

interface EventLike {
  key?: string
  shiftKey?: boolean
  isComposing?: boolean
  target: unknown
  preventDefault(): void
  stopPropagation(): void
}

/**
 * Lock the send action of the composer card around `anchor` without touching
 * the draft: capture-phase listeners swallow Enter in the editor and clicks on
 * the primary Send button before DSH's own handlers see them. DSH offers no
 * send-only lock (its composer block also disables typing), and DSH itself is
 * not modified. The primary button is the one carrying `aria-busy`; while it
 * is a Stop button (it then draws a <rect>) it stays usable.
 * @returns the unlock function.
 */
function lockSending(anchor: HTMLElementLike): () => void {
  const card = anchor.closest('[data-composer-card]')
  if (card === null) return () => {}
  const element = (target: unknown): HTMLElementLike | null =>
    typeof (target as HTMLElementLike | null)?.closest === 'function' ? target as HTMLElementLike : null
  const onKey = (event: EventLike): void => {
    if (event.key !== 'Enter' || event.shiftKey === true || event.isComposing === true) return
    if (element(event.target)?.closest('[data-composer-input]') == null) return
    event.preventDefault()
    event.stopPropagation()
  }
  const onClick = (event: EventLike): void => {
    const button = element(event.target)?.closest('button[aria-busy]')
    if (button == null || button.querySelector('rect') !== null) return
    event.preventDefault()
    event.stopPropagation()
  }
  card.addEventListener('keydown', onKey, true)
  card.addEventListener('click', onClick, true)
  return () => {
    card.removeEventListener('keydown', onKey, true)
    card.removeEventListener('click', onClick, true)
  }
}

/** Register the panel and the composer dropdown on a ctx that holds the mounted Remote. */
function registerUi(ctx: ClientContextLike): void {
  const store = new SelectionStore()
  // The guide entry is what makes an extension tab reachable from the sidebar's Start list.
  ctx.effect(() => ctx.sidebarRightTabs.register({
    id: TAB_ID,
    kind: TAB_KIND,
    priority: 'extension',
    title: () => 'Watt Code runtime',
    guide: [{
      id: 'open',
      order: 60,
      title: () => 'Watt Code runtime',
      description: () => 'Create, stop and inspect runtimes',
    }],
  }), 'watt-code-runtime: tab type')
  ctx.effect(() => ctx.slots.inject('sidebar.right.pane.tab', () => ctx.slots.register({
    name: 'sidebar.right.pane.tab',
    key: TAB_ID,
    inject: (sessionId: string) => ({ sessionId, remote: ctx.remote, store }),
  }, RuntimePanel)), 'watt-code-runtime: panel')
  ctx.effect(() => ctx.slots.inject('tool.call.toolview', () => ctx.slots.register({
    name: 'tool.call.toolview',
    key: TOOL_NAME,
  }, ExecuteCodeView)), 'watt-code-runtime: execute_code row')
  ctx.effect(() => ctx.slots.inject('tool.call.toolview', () => ctx.slots.register({
    name: 'tool.call.toolview',
    key: 'complete',
  }, FinalToolRow)), 'watt-code: complete row')
  ctx.effect(() => ctx.slots.inject('tool.call.toolview', () => ctx.slots.register({
    name: 'tool.call.toolview',
    key: 'give_up',
  }, FinalToolRow)), 'watt-code: give_up row')
  ctx.effect(() => ctx.uiConversation.events.register(finalDefinition), 'watt-code: final node')
  ctx.effect(() => ctx.slots.inject('conversation.chat.node', () => ctx.slots.register({
    name: 'conversation.chat.node',
    key: FINAL_NODE_KIND,
  }, FinalNodeView)), 'watt-code: final node view')
  ctx.effect(() => ctx.uiConversation.events.register(waitDefinition), 'watt-code: wait intent node')
  ctx.effect(() => ctx.slots.inject('conversation.chat.node', () => ctx.slots.register({
    name: 'conversation.chat.node',
    key: WAIT_NODE_KIND,
  }, ({ node }: { node: { data: { reason: string } } }) => createElement('div', {
    'data-watt-wait-intent': '',
    style: {
      fontFamily: 'inherit', fontSize: 'var(--dsh-content-font-size, 14px)', lineHeight: 'calc(24px + var(--dsh-content-font-delta, 0px))',
      color: 'var(--dsw-alias-label-primary)', background: 'light-dark(#f5f8fd, #202734)',
      border: '1px solid var(--dsw-alias-border-l1)', borderRadius: 10, padding: '8px 12px',
    },
  }, [
    createElement('div', { key: 'label', style: { color: 'var(--dsw-alias-label-secondary)', fontSize: 'var(--dsh-content-font-size-secondary, 13px)', lineHeight: 'calc(18px + var(--dsh-content-font-delta-secondary, 0px))' } }, 'Wait requested'),
    createElement('div', { key: 'reason', style: { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' } }, node.data.reason),
  ]))), 'watt-code: wait intent view')
  ctx.effect(() => ctx.uiConversation.events.register(swapDefinition), 'watt-code: swap notice')
  ctx.effect(() => ctx.slots.inject('conversation.chat.node', () => ctx.slots.register({
    name: 'conversation.chat.node',
    key: SWAP_NODE_KIND,
  }, SwapNoticeView)), 'watt-code: swap notice view')
  ctx.effect(() => ctx.slots.inject('conversation.input.overlay', () => ctx.slots.register({
    name: 'conversation.input.overlay',
    id: 'watt-code-slots',
    order: 100,
    inject: (sessionId: string) => ({ sessionId, manage: (request: ManagementRequest) => manage(ctx.remote, request) }),
  }, SlotsBubble)), 'watt-code: system prompt slots')
  ctx.effect(() => ctx.slots.inject('conversation.input.dock', () => ctx.slots.register({
    name: 'conversation.input.dock', id: 'watt-code-jobs', order: 101,
    inject: (sessionId: string) => ({
      sessionId,
      selection: (signal: AbortSignal) => ctx.remote.wattCodeRuntime.watchSelection(sessionId, signal),
      jobs: (signal: AbortSignal) => ctx.remote.wattCodeRuntime.watchJobs(signal),
      list: async () => {
        const reply = await manage(ctx.remote, { v: 2, method: 'list' })
        if (!reply.ok) throw new Error(`${reply.code}: ${reply.message}`)
        return reply.value as RuntimeSummary[]
      },
      stop: async (runtimeId: RuntimeId, jobId: JobId) => {
        const reply = await manage(ctx.remote, { v: 2, method: 'stopJob', runtimeId, jobId })
        if (!reply.ok) throw new Error(`${reply.code}: ${reply.message}`)
      },
    }),
  }, (source: Parameters<typeof ComposerJobs>[0]) => createElement(ComposerJobs, { ...source, key: source.sessionId }))), 'watt-code: composer jobs')
  const sessionServices = async (request: ManagementRequest) => {
    const reply = await manage(ctx.remote, request)
    if (!reply.ok) throw new Error(`${reply.code}: ${reply.message}`)
    return parseSessionServicesReply(reply.value)
  }
  const serviceSections = async (request: ManagementRequest) => {
    const reply = await manage(ctx.remote, request)
    if (!reply.ok) throw new Error(`${reply.code}: ${reply.message}`)
    return parseServiceSectionsReply(reply.value)
  }
  ctx.effect(() => ctx.slots.inject('conversation.input.dock', () => ctx.slots.register({
    name: 'conversation.input.dock', id: 'watt-code-services', order: 102,
    inject: (sessionId: string) => ({
      sessionId,
      subscribe: (refresh: () => void) => {
        const unsubscribe = store.subscribeServices(refresh)
        const controller = new AbortController()
        const watch = async () => {
          while (!controller.signal.aborted) {
            try {
              for await (const _ of ctx.remote.wattCodeRuntime.watchRuntimes(controller.signal)) refresh()
            } catch {
              // A reconnect starts a fresh stream and reads the registry again.
            }
            if (!controller.signal.aborted) await new Promise(resolve => setTimeout(resolve, 1000))
          }
        }
        void watch()
        return () => { unsubscribe(); controller.abort() }
      },
      get: () => sessionServices({ v: 2, method: 'sessionServices.get', sessionId }),
      set: (registrationId: import('../runtime-protocol.js').RegistrationId, on: boolean) => sessionServices({ v: 2, method: 'sessionServices.set', sessionId, registrationId, on }),
      sections: () => serviceSections({ v: 2, method: 'serviceSections.get', sessionId }),
      setSection: (registrationId: import('../runtime-protocol.js').RegistrationId, sectionId: string, order: unknown, include: boolean) =>
        serviceSections({ v: 2, method: 'serviceSections.set', sessionId, registrationId, sectionId, order: order as number, include }),
      update: (registrationId: import('../runtime-protocol.js').RegistrationId) => serviceSections({ v: 2, method: 'serviceSections.update', sessionId, registrationId }),
    }),
  }, (source: Parameters<typeof ServiceAllowlist>[0] & { sessionId: string }) => createElement(ServiceAllowlist, { ...source, key: source.sessionId }))), 'watt-code: service allowlist')
  ctx.effect(() => ctx.slots.inject('conversation.input.left', () => ctx.slots.register({
    name: 'conversation.input.left',
    id: 'watt-code-runtime',
    order: 100,
    inject: (sessionId: string) => ({ sessionId, remote: ctx.remote, store }),
  }, RuntimeInput)), 'watt-code-runtime: composer dropdown')
}

/**
 * Client plugin body: mount the Remote, then register the UI in a child that
 * injects `remote.wattCodeRuntime` (reading that namespace from the root ctx
 * is refused by cordis); the UI is withdrawn before the Remote.
 * @param ctx - client root Context.
 */
export async function apply(ctx: ClientContextLike): Promise<void> {
  const contribution = clientContribution()
  const unmountRemote = await ctx.remote.$mount({ ...contribution, descriptors: [...contribution.descriptors, selectionDescriptor(), jobsDescriptor()] })
  const ui = ctx.inject(['remote.wattCodeRuntime', ...inject.slice(1)], registerUi)
  try {
    await ui
  } catch (error) {
    await ui.dispose()
    await unmountRemote()
    throw error
  }
  ctx.effect(() => () => { void ui.dispose().then(unmountRemote) }, 'watt-code-runtime: remote')
}
