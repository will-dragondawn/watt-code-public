import { createElement, useEffect, useRef, useState } from 'react'
import { useDismissOnOutsidePointer } from '@deepseek-ai/dsh-client-ui-primitives'
import type { JobId } from '../runtime-protocol.js'
import { watchComposerJobs, type JobsSnapshot } from './composer-jobs-state.js'

interface ElementLike {
  focus(): void
  contains(target: unknown): boolean
  closest(selector: string): { querySelector(selector: string): { focus(): void } | null } | null
}

type Source = Omit<Parameters<typeof watchComposerJobs>[0], 'publish'>

export function ComposerJobs(source: Source): unknown {
  const [snapshot, setSnapshot] = useState<JobsSnapshot | null>(null)
  const [open, setOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState<ReadonlySet<JobId>>(new Set())
  const root = useRef<ElementLike | null>(null)
  const button = useRef<ElementLike | null>(null)
  const panel = useRef<ElementLike | null>(null)
  const watcher = useRef<ReturnType<typeof watchComposerJobs> | null>(null)
  const generation = useRef(0)
  useEffect(() => {
    const active = watchComposerJobs({ ...source, publish(next) {
      if (next === null || next.jobs.length === 0) {
        generation.current += 1
        if (root.current?.contains(document.activeElement)) {
          root.current.closest('[data-composer-seat]')?.querySelector('[contenteditable="true"]')?.focus()
        }
        setOpen(false)
        setError(null)
        setPending(new Set())
      }
      setSnapshot(next)
    } })
    watcher.current = active
    return () => { generation.current += 1; active.close(); watcher.current = null }
  }, [source.sessionId])
  useDismissOnOutsidePointer(root, open, setOpen)
  useEffect(() => { if (open) panel.current?.focus() }, [open])
  if (snapshot === null || snapshot.jobs.length === 0) return null
  const stop = async (jobId: JobId): Promise<void> => {
    const token = generation.current
    setError(null)
    setPending(before => new Set([...before, jobId]))
    try { await watcher.current?.stop(snapshot, jobId) } catch (cause) {
      if (token === generation.current) setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      if (token === generation.current) setPending(before => new Set([...before].filter(id => id !== jobId)))
    }
  }
  const label = `${String(snapshot.jobs.length)} ${snapshot.jobs.length === 1 ? 'job' : 'jobs'}`
  const blue = 'light-dark(#eaf2ff, #213452)'
  const ink = 'light-dark(#204c91, #c2d8ff)'
  const border = 'light-dark(#cddfff, #36527b)'
  return createElement('div', {
    ref: root,
    'data-watt-jobs-dock': '',
    style: { position: 'relative', display: 'flex', justifyContent: 'center', paddingTop: 8, marginInline: 'var(--dsh-composer-side-clearance, 16px)', pointerEvents: 'none' },
    onBlur: (event: { relatedTarget: unknown }) => {
      if (event.relatedTarget !== null && !root.current?.contains(event.relatedTarget)) setOpen(false)
    },
    onKeyDown: (event: { key: string, stopPropagation(): void, preventDefault(): void }) => {
      if (event.key === 'Escape' && open) {
        event.preventDefault()
        setOpen(false)
        button.current?.focus()
      }
      if (event.key !== 'Tab') event.stopPropagation()
    },
  }, [
    createElement('button', {
      key: 'trigger', ref: button, type: 'button', 'aria-expanded': open, 'aria-haspopup': 'dialog',
      onClick: () => { setOpen(!open) },
      style: {
        pointerEvents: 'auto', minWidth: 70, padding: '3px 12px', borderRadius: 999, cursor: 'pointer',
        background: open ? 'light-dark(#dbe9ff, #2a446a)' : blue, color: ink, border: `1px solid ${border}`,
        font: 'inherit', fontSize: 12, fontWeight: 600, lineHeight: '16px', fontVariantNumeric: 'tabular-nums',
      },
    }, label),
    !open ? null : createElement('div', {
      key: 'panel', ref: panel, role: 'dialog', 'aria-label': 'Background jobs', tabIndex: -1,
      style: {
        position: 'absolute', bottom: 'calc(100% + 6px)', left: '50%', transform: 'translateX(-50%)',
        width: 'min(320px, 100%)', maxHeight: 'min(260px, 36dvh)', display: 'flex', flexDirection: 'column',
        boxSizing: 'border-box', overflow: 'hidden', pointerEvents: 'auto', zIndex: 1,
        background: 'light-dark(#fff, #202734)', border: '1px solid var(--dsw-alias-border-l1)', borderRadius: 12,
        boxShadow: '0 8px 28px rgb(0 0 0 / 14%)', fontSize: 13,
      },
    }, [
      error === null ? null : createElement('div', {
        key: 'error', role: 'alert', style: { padding: '6px 12px', color: 'var(--dsw-alias-state-error-primary)', overflowWrap: 'anywhere' },
      }, error),
      createElement('ul', {
        key: 'list', 'data-watt-jobs-list': '',
        style: { listStyle: 'none', margin: 0, padding: 0, minHeight: 0, overflowY: 'auto', overscrollBehavior: 'contain' },
      }, snapshot.jobs.map((job, index) => {
        const cancelling = job.kind === 'call' && job.cancelling
        const stopping = pending.has(job.id)
        return createElement('li', {
          key: job.id,
          style: {
            display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) auto', alignItems: 'start', gap: 10, padding: '8px 12px',
            borderTop: index === 0 ? undefined : '1px solid var(--dsw-alias-border-l1)',
          },
        }, [
          createElement('div', { key: 'details', style: { overflowWrap: 'anywhere' } }, [
            createElement('div', { key: 'purpose', style: { fontWeight: 500, lineHeight: '18px' } }, job.purpose),
            createElement('time', {
              key: 'start', dateTime: job.startedAt, style: { color: 'var(--dsw-alias-label-secondary)', fontSize: 11, lineHeight: '15px' },
            }, `Started ${new Date(job.startedAt).toLocaleTimeString()}`),
          ]),
          createElement('button', {
            key: 'stop', type: 'button', 'aria-label': `Stop ${job.purpose}`, disabled: cancelling || stopping,
            onClick: () => { void stop(job.id) },
            style: {
              font: 'inherit', fontSize: 11, padding: '2px 7px', borderRadius: 6, color: 'inherit',
              background: 'transparent', border: '1px solid var(--dsw-alias-border-l1)',
              cursor: cancelling || stopping ? 'default' : 'pointer', opacity: cancelling || stopping ? 0.65 : 1,
            },
          }, cancelling ? 'Cancelling…' : stopping ? 'Stopping…' : 'Stop'),
        ])
      })),
    ]),
  ])
}
