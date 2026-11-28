/**
 * System prompt slots in the composer: a `# +N` bubble in the top-right corner
 * of the composer card (the card's overlay slot) and, on click, a popover that
 * edits the slots. Nothing changes until Apply; closing the popover drops the
 * edits. The bubble is grey, yellow when an applied file changed since (found
 * only when the popover opens or a turn ends), orange when the host could not
 * restore or auto-apply the slots.
 */

import { createElement, useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useDismissOnOutsidePointer } from '@deepseek-ai/dsh-client-ui-primitives'
import type { ManagementReply, ManagementRequest, SessionServicesReply } from '../runtime-protocol.js'
import { utf8Bytes } from '../runtime-protocol.js'
import type { SlotInput, SlotIssue, SlotsReply } from '../prompt-slots-protocol.js'
import type { ServiceSectionsReply } from '../service-sections-protocol.js'
import { sectionSource } from '../prompt-sequence.js'
import { SLOTS_MAX_BYTES } from '../prompt-slots-protocol.js'

const TITLE = 'System prompt sections'
/** Sent on the window by the Services box whenever what it shows changed. */
export const SECTIONS_CHANGED = 'watt-code:prompt-sections-changed'
const GREY = { color: 'var(--dsw-alias-label-secondary)', background: 'var(--dsw-alias-bg-hover, rgba(127,127,127,.15))', border: '1px solid transparent' }
const YELLOW = { color: '#a16207', background: 'rgba(234, 179, 8, 0.18)', border: '1px solid rgba(234, 179, 8, 0.7)' }
const ORANGE = { color: '#b45309', background: 'rgba(245, 158, 11, 0.16)', border: '1px solid rgba(245, 158, 11, 0.6)' }
/** Space kept free right of the draft text, beyond the bubble's own width. */
const TEXT_GAP = 16
/** A row: order, type, content, remove. */
const GRID = '52px 72px 1fr 24px'

interface SessionSnapshotLike {
  readonly running?: boolean
}

export interface SlotsBubbleProps {
  sessionId: string
  manage: (request: ManagementRequest) => Promise<ManagementReply>
  /** Standard slot prop: reactive Session list selector. */
  useSessions: (selector: (state: { readonly byId: Record<string, SessionSnapshotLike | undefined> }) => unknown) => unknown
}

interface ElementLike {
  closest(selector: string): ElementLike | null
  querySelector(selector: string): ElementLike | null
  readonly parentElement: ElementLike | null
  readonly offsetWidth: number
  style: Record<string, string>
}

interface KeyEventLike {
  key?: string
  preventDefault(): void
  stopPropagation(): void
}

const page = globalThis as unknown as {
  document: { body: unknown }
  getComputedStyle(element: ElementLike): { overflowY: string }
}

const stop = (event: { stopPropagation(): void }): void => { event.stopPropagation() }

/** One slots call; a failed management reply or carrier error becomes a message. */
async function call(props: SlotsBubbleProps, request: ManagementRequest): Promise<SlotsReply | string> {
  try {
    const reply = await props.manage(request)
    return reply.ok ? reply.value as SlotsReply : `${reply.code}: ${reply.message}`
  } catch (cause) {
    return String(cause)
  }
}

/** The draft's scroll box: the nearest ancestor of the editor, inside the card, that scrolls. */
function scrollBoxOf(card: ElementLike): ElementLike | null {
  let element = card.querySelector('[data-composer-input]')
  while (element !== null && element !== card) {
    const overflow = page.getComputedStyle(element).overflowY
    if (overflow === 'auto' || overflow === 'scroll') return element
    element = element.parentElement
  }
  return null
}

/** The slots bubble, in every session (the profile holds only Watt Code presets). */
export function SlotsBubble(props: SlotsBubbleProps): unknown {
  const running = props.useSessions(state => state.byId[props.sessionId]?.running) === true
  const [reply, setReply] = useState<SlotsReply | string | null>(null)
  const [open, setOpen] = useState(false)
  const button = useRef<ElementLike | null>(null)
  const root = useRef<unknown>(null)
  const panel = useRef<unknown>(null)
  const anchor = `--watt-slots-${useId().replaceAll(':', '')}`
  useDismissOnOutsidePointer(root, open, setOpen, panel)

  // The session's service sections that are in the prompt now; the Services box says when they may have changed.
  const [serviceCount, setServiceCount] = useState(0)
  const countServices = (): void => { void serviceRowsOf(props).then((rows) => { setServiceCount(rows.shown.length) }) }
  useEffect(() => {
    void call(props, { v: 2, method: 'slots.get', sessionId: props.sessionId }).then(setReply)
    countServices()
    const target = globalThis as unknown as { addEventListener(type: string, listener: () => void): void, removeEventListener(type: string, listener: () => void): void }
    target.addEventListener(SECTIONS_CHANGED, countServices)
    return () => { target.removeEventListener(SECTIONS_CHANGED, countServices) }
  }, [])
  // A turn ended (running -> idle): look for applied files that changed.
  const wasRunning = useRef(running)
  useEffect(() => {
    if (wasRunning.current && !running) void call(props, { v: 2, method: 'slots.check', sessionId: props.sessionId }).then(setReply)
    wasRunning.current = running
  }, [running])

  const ok = typeof reply === 'object' && reply?.ok === true ? reply : null
  const failed = typeof reply === 'string' || (reply !== null && !reply.ok)
  // Every section the prompt has after the fixed part: the applied slots and the open services' included sections.
  const count = ok !== null ? String(ok.slots.length + serviceCount) : typeof reply === 'object' && reply?.ok === false && reply.error === 'auto-apply-failed' ? String(serviceCount) : '?'
  const label = `# +${count}`
  const colors = failed ? ORANGE : ok !== null && ok.stale.length > 0 ? YELLOW : GREY
  const hint = typeof reply === 'string'
    ? reply
    : reply !== null && !reply.ok && 'detail' in reply
      ? reply.detail
      : ok !== null && ok.stale.length > 0
        ? `Changed since applied: ${ok.stale.map(index => { const slot = ok.slots[index]; return slot?.kind === 'file' ? slot.path : '' }).join(', ')}`
        : TITLE

  // The draft text keeps clear of the bubble: the card's scroll box gets a right padding.
  useEffect(() => {
    const element = button.current
    const card = element?.closest('[data-composer-card]') ?? null
    const box = card === null ? null : scrollBoxOf(card)
    if (element === null || box === null) return undefined
    const previous = box.style.paddingRight ?? ''
    box.style.paddingRight = `${String(element.offsetWidth + TEXT_GAP)}px`
    return () => { box.style.paddingRight = previous }
  }, [label])

  const onOpen = (): void => {
    if (open) {
      setOpen(false)
      return
    }
    setOpen(true)
    countServices()
    void call(props, { v: 2, method: 'slots.get', sessionId: props.sessionId }).then((got) => {
      setReply(got)
      if (typeof got === 'object' && got.ok) void call(props, { v: 2, method: 'slots.check', sessionId: props.sessionId }).then(setReply)
    })
  }
  const onKeyDown = (event: KeyEventLike): void => {
    if (event.key !== 'Escape' || !open) return
    event.preventDefault()
    event.stopPropagation()
    setOpen(false)
  }

  return createElement('span', { ref: root, style: { position: 'absolute', top: 8, right: 12, zIndex: 1 } }, [
    createElement('button', {
      key: 'bubble',
      ref: button,
      type: 'button',
      title: hint,
      'aria-label': `${TITLE}: ${count}`,
      'aria-haspopup': 'dialog',
      'aria-expanded': open,
      'data-watt-slots-bubble': failed ? 'failed' : colors === YELLOW ? 'stale' : 'ok',
      style: {
        anchorName: anchor,
        display: 'inline-flex',
        alignItems: 'center',
        height: 22,
        padding: '0 8px',
        borderRadius: 11,
        fontSize: 12,
        fontVariantNumeric: 'tabular-nums',
        cursor: 'pointer',
        ...colors,
      },
      onClick: onOpen,
      onKeyDown,
      onMouseDown: stop,
    }, label),
    open
      ? createPortal(createElement(SlotsPopover, {
        key: 'popover',
        props,
        reply,
        running,
        anchor,
        panel,
        onKeyDown,
        onApplied: (next: SlotsReply) => { setReply(next); setOpen(false) },
        onClose: () => { setOpen(false) },
      }), page.document.body)
      : null,
  ])
}

/** One editable row; `key` keeps React rows stable while the list changes. */
interface Row {
  key: number
  kind: 'text' | 'file'
  value: string
  /** As typed; the host says what is wrong with it. */
  order: string
  /** Its place in the applied list, for a row that came from it; rows move when their order changes. */
  applied?: number
  /** The order the list was last arranged by for this row. Typing does not change it, so nothing moves under the cursor. */
  placed?: number
}

/** A service section in the session's prompt: shown in its place, changed only in the Services box. */
interface ServiceRow {
  source: string
  label: string
  order: number
  bytes: number
}

function rowsOf(reply: SlotsReply | string | null): Row[] {
  if (typeof reply !== 'object' || reply === null || !reply.ok) return []
  return reply.slots.map((slot, index) => ({ key: index, kind: slot.kind, value: slot.kind === 'text' ? slot.text : slot.path, order: String(slot.order), applied: index, placed: slot.order }))
}

/** The order as the host should judge it: a whole number as a number, nothing as absent, anything else as typed. */
function orderOf(row: Row): unknown {
  const typed = row.order.trim()
  return typed === '' ? undefined : /^\d+$/.test(typed) ? Number(typed) : typed
}

function inputOf(row: Row): SlotInput {
  const order = orderOf(row) as number
  return row.kind === 'text' ? { kind: 'text', text: row.value, order } : { kind: 'file', path: row.value, order }
}

/** The session's service sections: every included one counts toward the limit, the open services' ones are shown. */
async function serviceRowsOf(props: SlotsBubbleProps): Promise<{ shown: ServiceRow[], bytes: number }> {
  try {
    const [sections, switches] = await Promise.all([
      props.manage({ v: 2, method: 'serviceSections.get', sessionId: props.sessionId }),
      props.manage({ v: 2, method: 'sessionServices.get', sessionId: props.sessionId }),
    ])
    if (!sections.ok || !switches.ok) return { shown: [], bytes: 0 }
    const open = new Set((switches.value as SessionServicesReply).services.filter(service => service.on).map(service => service.registrationId))
    const rows = (sections.value as ServiceSectionsReply).copies.flatMap(copy => copy.sections.filter(section => section.include).map(section => ({
      open: open.has(copy.registrationId),
      row: { source: sectionSource(copy.name, section.id), label: `service ${copy.name} · ${section.title}`, order: section.order, bytes: utf8Bytes(section.text) },
    })))
    return { shown: rows.filter(item => item.open).map(item => item.row).sort((left, right) => left.order - right.order), bytes: rows.reduce((sum, item) => sum + item.row.bytes, 0) }
  } catch {
    return { shown: [], bytes: 0 }
  }
}

interface PopoverProps {
  props: SlotsBubbleProps
  reply: SlotsReply | string | null
  running: boolean
  anchor: string
  panel: unknown
  onKeyDown: (event: KeyEventLike) => void
  onApplied: (reply: SlotsReply) => void
  onClose: () => void
}

function SlotsPopover(p: PopoverProps): unknown {
  const applied = typeof p.reply === 'object' && p.reply?.ok === true ? p.reply : null
  const [rows, setRows] = useState<Row[]>(rowsOf(p.reply))
  const [nextKey, setNextKey] = useState(rows.length)
  const [issues, setIssues] = useState<SlotIssue[]>([])
  const [problem, setProblem] = useState<string | null>(null)
  const [applying, setApplying] = useState(false)
  const [services, setServices] = useState<{ shown: ServiceRow[], bytes: number }>({ shown: [], bytes: 0 })
  useEffect(() => { void serviceRowsOf(p.props).then(setServices) }, [])
  // The rows follow the host's list until the user edits; get and check may land after opening.
  const [edited, setEdited] = useState(false)
  useEffect(() => { if (!edited) setRows(rowsOf(p.reply)) }, [p.reply])

  const edit = (next: Row[]): void => {
    setEdited(true)
    setIssues([])
    setProblem(null)
    setRows(next)
  }
  /** A row as applied: same kind and value at the same place. */
  const appliedAt = (row: Row): SlotInput | undefined => {
    const slot = row.applied === undefined ? undefined : applied?.slots[row.applied]
    if (slot === undefined || slot.kind !== row.kind) return undefined
    return (slot.kind === 'text' ? slot.text : slot.path) === row.value ? slot : undefined
  }
  const bytesOf = (row: Row): number | null =>
    row.kind === 'text' ? utf8Bytes(row.value) : appliedAt(row) !== undefined ? applied?.bytes[row.applied ?? -1] ?? null : null
  /**
   * Arrange the list as the prompt will have it; a row without a usable order goes last. Run when an order
   * field is left or Enter is pressed in it, never while typing.
   */
  const sortRows = (): void => {
    const typed = (row: Row): number | undefined => { const order = orderOf(row); return typeof order === 'number' ? order : undefined }
    const next = rows.map((row): Row => { const { placed: _old, ...rest } = row; const placed = typed(row); return placed === undefined ? rest : { ...rest, placed } })
      .sort((left, right) => (left.placed ?? Number.POSITIVE_INFINITY) - (right.placed ?? Number.POSITIVE_INFINITY))
    if (next.every((row, index) => { const now = rows[index]; return now !== undefined && row.key === now.key && row.placed === now.placed })) return
    setIssues([])
    setRows(next)
  }
  const known = rows.map(bytesOf)
  const total = known.reduce<number>((sum, value) => sum + (value ?? 0), services.bytes)
  const partial = known.some(value => value === null)
  const over = total > SLOTS_MAX_BYTES

  const apply = async (): Promise<void> => {
    setApplying(true)
    const got = await call(p.props, { v: 2, method: 'slots.apply', sessionId: p.props.sessionId, slots: rows.map(inputOf) })
    setApplying(false)
    if (typeof got === 'string') {
      setProblem(got)
      return
    }
    if (got.ok) {
      p.onApplied(got)
      return
    }
    if (got.error === 'invalid') setIssues(got.issues)
    else if (got.error === 'too-large') setProblem(`The sections have ${String(got.total)} bytes; the limit is ${String(got.max)}.`)
    else setProblem(got.detail)
  }

  const restoreProblem = typeof p.reply === 'string' ? p.reply : p.reply !== null && !p.reply.ok && 'detail' in p.reply ? p.reply.detail : null
  const field = { boxSizing: 'border-box', width: '100%', font: 'inherit', fontSize: 12, padding: '4px 6px', borderRadius: 6, border: '1px solid var(--dsw-alias-border-primary, rgba(127,127,127,.4))', background: 'transparent', color: 'inherit' }

  const rowView = (row: Row, index: number): unknown => {
    const issue = issues.find(item => item.index === index)
    const stale = applied !== null && row.applied !== undefined && applied.stale.includes(row.applied) && appliedAt(row) !== undefined
    const bytes = known[index]
    const note = issue !== undefined
      ? createElement('span', { key: 'note', role: 'alert', 'data-watt-slot-issue': issue.reason, style: { color: 'var(--dsw-alias-state-error-primary)' } }, issue.detail)
      : createElement('span', { key: 'note', style: { color: stale ? YELLOW.color : 'var(--dsw-alias-label-tertiary)' } },
        `${bytes === null ? '— bytes (read on Apply)' : `${String(bytes)} bytes`}${stale ? ' · changed since applied' : ''}`)
    return createElement('div', {
      key: row.key,
      'data-watt-slot-row': String(index),
      style: { display: 'grid', gridTemplateColumns: GRID, gap: 6, alignItems: 'start', padding: '6px 0' },
    }, [
      createElement('input', {
        key: 'order',
        'aria-label': 'Order',
        title: 'Order: sections are added from the lowest to the highest',
        'data-watt-slot-order': '',
        inputMode: 'numeric',
        value: row.order,
        placeholder: 'Order',
        style: field,
        onChange: (event: { target: { value: string } }) => { edit(rows.map((item, at) => at === index ? { ...item, order: event.target.value } : item)) },
        onBlur: sortRows,
        onKeyDown: (event: KeyEventLike) => { if (event.key === 'Enter') sortRows() },
      }),
      createElement('select', {
        key: 'kind',
        'aria-label': 'Section type',
        'data-watt-slot-kind': '',
        value: row.kind,
        style: { ...field, padding: '4px 2px' },
        onChange: (event: { target: { value: string } }) => {
          edit(rows.map((item, at) => at === index ? { ...item, kind: event.target.value === 'file' ? 'file' : 'text' } : item))
        },
      }, [createElement('option', { key: 'text', value: 'text' }, 'Text'), createElement('option', { key: 'file', value: 'file' }, 'File')]),
      createElement('div', { key: 'value', style: { display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 } }, [
        row.kind === 'text'
          ? createElement('textarea', {
            key: 'input',
            'aria-label': 'Section text',
            'data-watt-slot-value': '',
            rows: 3,
            value: row.value,
            placeholder: 'Instructions to add to the system prompt',
            style: { ...field, resize: 'vertical' },
            onChange: (event: { target: { value: string } }) => { edit(rows.map((item, at) => at === index ? { ...item, value: event.target.value } : item)) },
          })
          : createElement('input', {
            key: 'input',
            'aria-label': 'File path',
            'data-watt-slot-value': '',
            value: row.value,
            placeholder: 'Absolute path, or relative to the project',
            style: field,
            onChange: (event: { target: { value: string } }) => { edit(rows.map((item, at) => at === index ? { ...item, value: event.target.value } : item)) },
          }),
        note,
      ]),
      createElement('button', {
        key: 'remove',
        type: 'button',
        title: 'Remove section',
        'aria-label': 'Remove section',
        'data-watt-slot-remove': '',
        style: { border: 0, background: 'transparent', color: 'var(--dsw-alias-label-secondary)', cursor: 'pointer', fontSize: 16, lineHeight: '24px', padding: 0 },
        onClick: () => { edit(rows.filter((_item, at) => at !== index)) },
      }, '×'),
    ])
  }

  const serviceView = (row: ServiceRow): unknown => createElement('div', {
    key: `service ${row.source}`,
    'data-watt-slot-service': row.source.slice('service '.length),
    style: { display: 'grid', gridTemplateColumns: GRID, gap: 6, alignItems: 'start', padding: '6px 0', color: 'var(--dsw-alias-label-secondary)' },
  }, [
    createElement('span', { key: 'order', 'data-watt-slot-service-order': '', style: { padding: '4px 6px', fontVariantNumeric: 'tabular-nums' } }, String(row.order)),
    createElement('span', { key: 'kind', style: { padding: '4px 2px' } }, 'Service'),
    createElement('div', { key: 'value', style: { display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0, padding: '4px 0' } }, [
      createElement('span', { key: 'label' }, row.label),
      createElement('span', { key: 'note', style: { color: 'var(--dsw-alias-label-tertiary)' } }, `${String(row.bytes)} bytes · Set in the Services box`),
    ]),
  ])
  // A service section stands before the first row arranged at a higher order; while a number is being typed nothing moves.
  const before = (row: ServiceRow): number => {
    const at = rows.findIndex(item => (item.placed ?? Number.POSITIVE_INFINITY) > row.order)
    return at < 0 ? rows.length : at
  }
  const listed = [
    ...rows.flatMap((row, index) => [...services.shown.filter(item => before(item) === index).map(serviceView), rowView(row, index)]),
    ...services.shown.filter(item => before(item) === rows.length).map(serviceView),
  ]

  const disabled = applying || p.running || over
  const reason = p.running ? 'The model is working; Apply when the turn ends.' : over ? `Over the ${String(SLOTS_MAX_BYTES)}-byte limit.` : null
  // Keys, clicks and pointer events stop here: React bubbles portal events
  // through the component tree, so an Enter here would reach the composer.
  return createElement('div', {
    ref: p.panel,
    role: 'dialog',
    'aria-label': TITLE,
    'data-watt-slots-popover': '',
    onKeyDown: (event: KeyEventLike) => { p.onKeyDown(event); event.stopPropagation() },
    onKeyUp: stop,
    onKeyPress: stop,
    onClick: stop,
    onMouseDown: stop,
    onPointerDown: stop,
    style: {
      position: 'fixed',
      positionAnchor: p.anchor,
      right: 'anchor(right)',
      bottom: 'calc(anchor(top) + 8px)',
      zIndex: 1100,
      width: 'min(520px, calc(100vw - 24px))',
      maxHeight: 'min(70vh, 640px)',
      overflowY: 'auto',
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
    createElement('div', { key: 'heading', style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 } }, [
      createElement('span', { key: 'title', style: { fontWeight: 600 } }, TITLE),
      createElement('button', {
        key: 'close',
        type: 'button',
        'aria-label': 'Close without applying',
        title: 'Close without applying',
        style: { border: 0, background: 'transparent', color: 'var(--dsw-alias-label-secondary)', cursor: 'pointer', fontSize: 16 },
        onClick: p.onClose,
      }, '×'),
    ]),
    createElement('p', { key: 'explain', style: { margin: '0 0 6px', color: 'var(--dsw-alias-label-tertiary)' } },
      'Added after the system prompt from the next request on, lowest order first. Files are read when you Apply.'),
    restoreProblem === null ? null : createElement('p', { key: 'restore', role: 'alert', 'data-watt-slots-problem': '', style: { margin: '4px 0', color: ORANGE.color } }, restoreProblem),
    ...listed,
    createElement('button', {
      key: 'add',
      type: 'button',
      'data-watt-slot-add': '',
      style: { margin: '6px 0', padding: '4px 10px', borderRadius: 6, border: '1px dashed var(--dsw-alias-border-primary, rgba(127,127,127,.5))', background: 'transparent', color: 'inherit', cursor: 'pointer', font: 'inherit' },
      onClick: () => { edit([...rows, { key: nextKey, kind: 'text', value: '', order: '' }]); setNextKey(nextKey + 1) },
    }, 'Add section'),
    problem === null ? null : createElement('p', { key: 'problem', role: 'alert', style: { margin: '4px 0', color: 'var(--dsw-alias-state-error-primary)' } }, problem),
    createElement('div', { key: 'footer', style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, borderTop: '1px solid var(--dsw-alias-border-primary, rgba(127,127,127,.25))', paddingTop: 8, marginTop: 4 } }, [
      createElement('span', { key: 'total', 'data-watt-slots-total': '', style: { color: over ? 'var(--dsw-alias-state-error-primary)' : 'var(--dsw-alias-label-secondary)' } },
        `${partial ? '≥ ' : ''}${String(total)} / ${String(SLOTS_MAX_BYTES)} bytes`),
      createElement('span', { key: 'actions', style: { display: 'inline-flex', gap: 8, alignItems: 'center' } }, [
        reason === null ? null : createElement('span', { key: 'reason', style: { color: 'var(--dsw-alias-label-tertiary)' } }, reason),
        // DSH's own primary-button pair: the fill and the label flip together
        // with the theme (brand-primary alone is near-white in the dark theme).
        createElement('button', {
          key: 'apply',
          type: 'button',
          disabled,
          'data-watt-slots-apply': '',
          style: { padding: '4px 14px', borderRadius: 6, border: 0, font: 'inherit', fontWeight: 600, cursor: disabled ? 'not-allowed' : 'pointer', opacity: disabled ? 0.5 : 1, background: 'var(--dsw-alias-button-primary-fill, #4d6bfe)', color: 'var(--dsw-alias-label-primary-foreground, #fff)' },
          onClick: () => { void apply() },
        }, applying ? 'Applying…' : 'Apply'),
      ]),
    ]),
  ])
}
