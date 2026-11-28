/// <reference lib="dom" />
import { createElement as h, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useDismissOnOutsidePointer } from '@deepseek-ai/dsh-client-ui-primitives'
import type { RegistrationId, SessionServicesReply } from '../runtime-protocol.js'
import type { ServiceSectionsReply, SessionSection } from '../service-sections-protocol.js'
import { SECTIONS_CHANGED } from './slots-view.js'

interface Source {
  subscribe(refresh: () => void): () => void
  get(): Promise<SessionServicesReply>
  set(registrationId: RegistrationId, on: boolean): Promise<SessionServicesReply>
  /** The session's own copy of the services' instructions (service-instructions-prompt R9, R11). */
  sections(): Promise<ServiceSectionsReply>
  setSection(registrationId: RegistrationId, sectionId: string, order: unknown, include: boolean): Promise<ServiceSectionsReply>
  update(registrationId: RegistrationId): Promise<ServiceSectionsReply>
}

/** One section of the session's copy: include, title, order. The order is saved on Enter or when the field is left. */
function SectionRow(props: { name: string, section: SessionSection, disabled: boolean, save: (order: unknown, include: boolean) => void }): unknown {
  const stored = String(props.section.order)
  const [typed, setTyped] = useState(stored)
  useEffect(() => { setTyped(stored) }, [stored])
  // What was last sent for saving: leaving the field after Enter must not send a refused value again.
  const tried = useRef(stored)
  useEffect(() => { tried.current = stored }, [stored])
  const commit = () => {
    const text = typed.trim()
    if (text === stored || text === tried.current) return
    tried.current = text
    // The host judges it: a whole number as a number, nothing as absent, anything else as typed.
    props.save(text === '' ? null : /^\d+$/.test(text) ? Number(text) : text, props.section.include)
  }
  return h('div', {
    'data-watt-allowlist-section': `${props.name}/${props.section.id}`,
    style: { display: 'flex', alignItems: 'center', gap: 6, padding: '2px 10px 2px 26px', fontSize: 12, color: props.section.include ? undefined : 'var(--dsw-alias-label-secondary)' },
  }, [
    h('input', { key: 'include', type: 'checkbox', 'aria-label': `Include ${props.section.title}`, checked: props.section.include, disabled: props.disabled, onChange: () => { props.save(props.section.order, !props.section.include) } }),
    h('span', { key: 'title', title: props.section.title, style: { flex: '1 1 auto', minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, props.section.title),
    h('input', {
      key: 'order', 'aria-label': `Order of ${props.section.title}`, 'data-watt-allowlist-section-order': '', inputMode: 'numeric', value: typed, disabled: props.disabled,
      // Red while the field shows something that is not what is saved (being typed, or refused).
      'aria-invalid': typed.trim() !== stored,
      style: { width: 40, boxSizing: 'border-box', font: 'inherit', fontSize: 12, padding: '1px 4px', borderRadius: 4, border: `1px solid ${typed.trim() !== stored ? 'var(--dsw-alias-state-error-primary)' : 'var(--dsw-alias-border-l2)'}`, background: 'transparent', color: 'inherit', textAlign: 'right' },
      onChange: (event: { target: { value: string } }) => { setTyped(event.target.value); tried.current = stored },
      onBlur: commit,
      onKeyDown: (event: { key: string, stopPropagation(): void }) => { event.stopPropagation(); if (event.key === 'Enter') commit() },
    }),
  ])
}

/** The box's width, and the gap between it and the composer card (R6, service-allowlist R8). */
const BOX_WIDTH = 192
const BOX_GAP = 16
/** R7: `open` means expanded; no value, any other value, or no storage at all means collapsed. */
const COLLAPSE_KEY = 'watt-code:services-box'
const ROW_DIFFERS = 'Differs from the service\'s current instructions. Update replaces this session\'s copy.'
const COLLAPSED_DIFFERS = 'A service\'s instructions differ from this session\'s copy'

function readCollapsed(): boolean {
  try { return localStorage.getItem(COLLAPSE_KEY) !== 'open' } catch { return true }
}

function writeCollapsed(collapsed: boolean): void {
  try { localStorage.setItem(COLLAPSE_KEY, collapsed ? 'collapsed' : 'open') } catch { /* R7: a failure is not recorded, and the box still changes */ }
}

export function ServiceAllowlist(source: Source): unknown {
  const anchor = useRef<HTMLDivElement | null>(null)
  const trigger = useRef<HTMLButtonElement | null>(null)
  const popover = useRef<HTMLDivElement | null>(null)
  const [rows, setRows] = useState<SessionServicesReply['services']>([])
  const [position, setPosition] = useState({ right: 0, bottom: 0, wide: false, jobs: false })
  const [open, setOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [sections, setSections] = useState<ServiceSectionsReply>({ copies: [], updatable: [] })
  /** Why the last section change or Update was refused; the next one that is saved clears it. */
  const [refusal, setRefusal] = useState<string | null>(null)
  const [pending, setPending] = useState(false)
  /** R6, R7: one switch for all sessions, kept in this browser. */
  const [collapsed, setCollapsed] = useState(readCollapsed)
  /** R5: which services show their section rows; not kept, so a reload starts folded. */
  const [expanded, setExpanded] = useState<ReadonlySet<RegistrationId>>(() => new Set())
  // Copies of services that were removed or registered again: sent nowhere, but their included sections
  // still hold their orders and bytes in this session, so they stay listed and can be taken out.
  const removed = sections.copies.filter(copy => copy.sections.length > 0 && !rows.some(row => row.registrationId === copy.registrationId))
  const shown = rows.length > 0 || removed.length > 0
  const revision = useRef(0)
  const saving = useRef(false)
  const refreshAfterSave = useRef(false)
  const refreshNow = useRef<(() => void) | null>(null)
  useEffect(() => {
    const refresh = () => {
      if (saving.current) { refreshAfterSave.current = true; return }
      const id = ++revision.current
      void source.get().then(
        reply => { if (id === revision.current) { setRows(reply.services); setError(null) } },
        cause => { if (id === revision.current) setError(String(cause)) },
      )
      void source.sections().then(reply => { if (id === revision.current) setSections(reply) }, () => undefined)
    }
    refreshNow.current = refresh
    refresh()
    const unsubscribe = source.subscribe(refresh)
    return () => { ++revision.current; refreshNow.current = null; unsubscribe() }
  }, [])
  useEffect(() => {
    const marker = anchor.current
    const seat = marker?.closest('[data-composer-seat]')
    const chat = seat?.closest('[data-conversation-content]')
    if (!marker || !seat || !chat) return
    const selector = '[data-composer-card]'
    const measure = () => {
      const card = seat.querySelector(selector)?.getBoundingClientRect()
      if (!card) return
      const job = seat.querySelector('[data-watt-jobs-dock] button')?.getBoundingClientRect()
      const wide = chat.getBoundingClientRect().right - card.right >= 208
      const next = { right: card.right + (wide ? BOX_WIDTH + BOX_GAP : 0), bottom: wide ? card.bottom : job?.bottom ?? marker.getBoundingClientRect().bottom, wide, jobs: !!job }
      setPosition(old => old.right === next.right && old.bottom === next.bottom && old.wide === next.wide && old.jobs === next.jobs ? old : next)
    }
    const resize = new ResizeObserver(measure)
    for (const element of [chat, seat, marker, seat.querySelector(selector)]) if (element) resize.observe(element)
    const observer = new MutationObserver(measure)
    observer.observe(seat, { childList: true, subtree: true })
    window.addEventListener('resize', measure)
    window.addEventListener('scroll', measure, true)
    measure()
    return () => { resize.disconnect(); observer.disconnect(); window.removeEventListener('resize', measure); window.removeEventListener('scroll', measure, true) }
  }, [shown])
  // The slots bubble counts the sections in the prompt: tell it whenever a switch or a section changed.
  useEffect(() => { window.dispatchEvent(new Event(SECTIONS_CHANGED)) }, [rows, sections])
  const close = () => { setOpen(false) }
  useDismissOnOutsidePointer(trigger, open, close, popover)
  useEffect(() => { close() }, [position.wide, !shown])
  useEffect(() => {
    if (!open) return
    popover.current?.focus()
    const dismiss = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      event.stopPropagation()
      setOpen(false)
      trigger.current?.focus()
    }
    window.addEventListener('keydown', dismiss, true)
    return () => { window.removeEventListener('keydown', dismiss, true) }
  }, [open])
  const toggle = async (registrationId: RegistrationId, on: boolean) => {
    if (saving.current) return
    saving.current = true
    const id = ++revision.current
    setPending(true)
    setError(null)
    try {
      const reply = await source.set(registrationId, on)
      if (id === revision.current) setRows(reply.services)
    } catch (cause) { if (id === revision.current) setError(String(cause)) }
    finally {
      saving.current = false
      if (id === revision.current) setPending(false)
      // The toggle took a revision of its own, so a sections answer already in flight was dropped. Read
      // again: R3 needs this session's updatable to show the mark and Update on the row that was just
      // switched on. This also covers a read that was deferred to us while the save ran.
      refreshAfterSave.current = false
      refreshNow.current?.()
    }
  }
  // Section saves run one after another: a click that lands while an order is being saved is kept, not dropped.
  const sectionSaves = useRef<Promise<void>>(Promise.resolve())
  const saveSections = (change: () => Promise<ServiceSectionsReply>): void => {
    sectionSaves.current = sectionSaves.current.then(async () => {
      saving.current = true
      setPending(true)
      try {
        setSections(await change())
        setRefusal(null)
      } catch (cause) {
        setRefusal(cause instanceof Error ? cause.message.replace(/^BAD_REQUEST: /, '') : String(cause))
      } finally {
        saving.current = false
        setPending(false)
        if (refreshAfterSave.current) {
          refreshAfterSave.current = false
          refreshNow.current?.()
        }
      }
    })
  }
  const count = `${rows.filter(row => row.on).length}/${rows.length}`
  const { right, bottom, wide, jobs } = position
  const surface = { color: 'var(--dsw-alias-label-primary)', background: 'var(--dsw-specific-input-major)', border: '1px solid var(--dsw-alias-border-l2)', borderRadius: 8 }
  const floating = { position: 'fixed', zIndex: 12, left: right, top: bottom, transform: 'translate(-100%, -100%)' }
  const sectionsOf = (registrationId: RegistrationId): readonly SessionSection[] => sections.copies.find(copy => copy.registrationId === registrationId)?.sections ?? []
  // R5: a service whose copy holds sections folds them under its own row; nothing is expanded until it is clicked.
  const expandButton = (registrationId: RegistrationId, name: string, folded: boolean) => h('button', {
    key: `expand:${registrationId}`, type: 'button', 'data-watt-allowlist-expand': name, 'aria-expanded': !folded,
    'aria-label': `${folded ? 'Show' : 'Hide'} ${name}'s instructions`,
    style: { flex: '0 0 auto', width: 16, padding: 0, border: 'none', background: 'transparent', color: 'inherit', font: 'inherit', fontSize: 10, lineHeight: '16px', cursor: 'pointer' },
    onClick: () => {
      setExpanded((old) => {
        const next = new Set(old)
        if (next.has(registrationId)) next.delete(registrationId)
        else next.add(registrationId)
        return next
      })
    },
  }, folded ? '\u25b8' : '\u25be')
  const sectionRows = (registrationId: RegistrationId, name: string) => [...sectionsOf(registrationId)].sort((left, right) => left.order - right.order).map(section => h(SectionRow, {
    key: `${registrationId}/${section.id}`, name, section, disabled: pending,
    save: (order: unknown, include: boolean) => { saveSections(() => source.setSection(registrationId, section.id, order, include)) },
  }))
  // R3: a service is marked only while it is open in this session and Update would change its copy.
  const differs = (registrationId: RegistrationId, on: boolean) => on && sections.updatable.includes(registrationId)
  const anyDiffers = rows.some(row => differs(row.registrationId, row.on))
  const marked = anyDiffers ? { color: 'var(--dsw-alias-state-error-primary)' } : {}
  const list = (box: boolean) => h('div', {
    ...(box ? { 'data-watt-allowlist': 'box' } : { 'data-watt-allowlist-popover': '', ref: popover, role: 'dialog', 'aria-label': 'Services', tabIndex: -1 }),
    style: { ...surface, ...floating, top: box ? bottom : (trigger.current?.getBoundingClientRect().top ?? bottom - 24) - 6, width: BOX_WIDTH, maxHeight: 240, boxSizing: 'border-box', display: 'flex', flexDirection: 'column', overflow: 'hidden' },
  }, [
    h('div', { key: 'header', style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '6px 10px' } }, [
      h('span', { key: 'label' }, 'Services'),
      h('span', { key: 'right' }, [
        h('span', { key: 'count', 'data-watt-allowlist-count': '' }, count),
        // R6: only the wide box folds; the popover has no such button (R9).
        box
          ? h('button', {
            key: 'collapse', type: 'button', 'data-watt-allowlist-collapse': '', 'aria-label': 'Collapse', title: 'Collapse',
            style: { marginLeft: 8, padding: 0, border: 'none', background: 'transparent', color: 'inherit', font: 'inherit', cursor: 'pointer' },
            onClick: () => { setCollapsed(true); writeCollapsed(true) },
          }, '\u00bb')
          : null,
      ]),
    ]),
    error === null ? null : h('div', { key: 'error', role: 'alert', style: { overflowWrap: 'anywhere' } }, error),
    h('div', { key: 'rows', style: { overflowY: 'auto', overscrollBehavior: 'contain' } }, rows.flatMap((row) => {
      const stale = differs(row.registrationId, row.on)
      const folded = !expanded.has(row.registrationId)
      return [
        h('div', { key: row.registrationId, ...(stale ? { 'data-watt-allowlist-stale': '' } : {}), style: { display: 'flex', alignItems: 'center', paddingRight: 10 } }, [
          sectionsOf(row.registrationId).length > 0 ? expandButton(row.registrationId, row.name, folded) : null,
          h('label', {
            key: 'switch', 'data-watt-allowlist-row': row.name, 'aria-checked': row.on,
            style: { flex: '1 1 auto', minWidth: 0, display: 'flex', alignItems: 'center', gap: 8, padding: '5px 10px', cursor: 'pointer', color: row.on ? undefined : 'var(--dsw-alias-label-secondary)' },
          }, [
            h('input', { key: 'check', type: 'checkbox', checked: row.on, disabled: pending, onChange: () => { void toggle(row.registrationId, !row.on) } }),
            h('span', { key: 'name', ...(stale ? { title: ROW_DIFFERS } : {}), style: { minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', color: stale ? 'var(--dsw-alias-state-error-primary)' : undefined } }, row.name),
          ]),
          // R4: Update is on the marked rows only.
          stale
            ? h('button', {
              key: 'update', type: 'button', 'data-watt-allowlist-update': row.name, disabled: pending, title: ROW_DIFFERS,
              style: { flex: '0 0 auto', font: 'inherit', fontSize: 11, padding: '1px 6px', borderRadius: 4, border: '1px solid var(--dsw-alias-border-l2)', background: 'transparent', color: 'inherit', cursor: 'pointer' },
              onClick: () => { saveSections(() => source.update(row.registrationId)) },
            }, 'Update')
            : null,
        ]),
        ...folded ? [] : sectionRows(row.registrationId, row.name),
      ]
    }).concat(removed.flatMap((copy) => {
      const folded = !expanded.has(copy.registrationId)
      return [
        h('div', { key: copy.registrationId, style: { display: 'flex', alignItems: 'center', paddingRight: 10 } }, [
          expandButton(copy.registrationId, copy.name, folded),
          h('div', { 'data-watt-allowlist-removed': copy.name, title: 'This service was removed or registered again; its sections are not sent', style: { flex: '1 1 auto', minWidth: 0, padding: '5px 10px', color: 'var(--dsw-alias-label-secondary)' } }, `${copy.name} (removed)`),
        ]),
        ...folded ? [] : sectionRows(copy.registrationId, copy.name),
      ]
    }))),
    refusal === null ? null : h('div', { key: 'refusal', role: 'alert', 'data-watt-allowlist-refusal': '', style: { padding: '4px 10px', fontSize: 12, overflowWrap: 'anywhere', color: 'var(--dsw-alias-state-error-primary)' } }, refusal),
  ])
  if (!shown) return null
  return h('div', { ref: anchor, style: { height: wide || jobs ? 0 : 24 } }, right > 0 && createPortal(wide
    ? collapsed
      // R6: the bubble sits on the box's left edge and bottom edge; clicking it opens the box again.
      ? h('button', {
        key: 'bubble', type: 'button', ref: trigger, 'data-watt-allowlist': 'bubble',
        ...(anyDiffers ? { 'data-watt-allowlist-stale': '', title: COLLAPSED_DIFFERS } : {}),
        style: { ...surface, ...marked, position: 'fixed', zIndex: 12, left: right - BOX_WIDTH, top: bottom, transform: 'translateY(-100%)', padding: '3px 12px', borderRadius: 999, fontSize: 12, lineHeight: '16px', cursor: 'pointer' },
        onClick: () => { setCollapsed(false); writeCollapsed(false) },
      }, ['Services ', h('span', { key: 'count', 'data-watt-allowlist-count': '' }, count)])
      : list(true)
    : [
      h('button', { key: 'chip', ref: trigger, type: 'button', 'data-watt-allowlist': 'chip', ...(anyDiffers ? { 'data-watt-allowlist-stale': '', title: COLLAPSED_DIFFERS } : {}), 'aria-expanded': open, 'aria-haspopup': 'dialog', style: { ...surface, ...marked, ...floating, padding: '3px 12px', borderRadius: 999, fontSize: 12, lineHeight: '16px', cursor: 'pointer' }, onClick: () => { setOpen(!open) } }, ['Services ', h('span', { key: 'count', 'data-watt-allowlist-count': '' }, count)]),
      open ? h('div', { key: 'popover' }, list(false)) : null,
    ], document.body))
}
