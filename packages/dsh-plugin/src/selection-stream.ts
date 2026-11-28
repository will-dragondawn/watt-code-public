/**
 * The three change streams a client watches: this session's selection, the
 * runtime set, and the job lists. Each gives a ready signal first, then one
 * item per change, until abort/return.
 *
 * The selection stream keeps every change and carries the value: a watcher
 * must see "A then empty then B", not just the latest state. The others only
 * say "read it again", so changes a consumer has not pulled yet coalesce into
 * one item.
 */

import type { JobsChanged, RuntimeId, RuntimesChanged, SelectionChanged } from './runtime-protocol.js'

/** The first item of every stream: it is subscribed, so reading state now cannot miss a change. */
export const READY: unique symbol = Symbol('ready')

type Change<T> = T | typeof READY

class ChangeQueue<T> {
  private readonly pending: T[] = []
  private closed = false
  private waiter: (() => void) | undefined

  /** `coalesce`: a consumer that has not pulled yet sees one item for a burst. */
  constructor(private readonly coalesce = false) {}

  push(value: T): void {
    if (this.coalesce && this.pending.length > 0) return
    this.pending.push(value)
    this.waiter?.()
  }

  close(): void {
    this.closed = true
    this.waiter?.()
  }

  /** The next pushed value; undefined once the stream ended or the signal aborted. */
  async next(signal: AbortSignal): Promise<T | undefined> {
    while (true) {
      if (signal.aborted) return undefined
      if (this.pending.length > 0) return this.pending.shift()
      if (this.closed) return undefined
      await new Promise<void>((resolve, reject) => {
        const wake = (): void => {
          signal.removeEventListener('abort', abort)
          this.waiter = undefined
          resolve()
        }
        const abort = (): void => {
          this.waiter = undefined
          reject(signal.reason instanceof Error ? signal.reason : new Error('stream aborted'))
        }
        this.waiter = wake
        signal.addEventListener('abort', abort, { once: true })
      })
    }
  }
}

/** Subscribe first, yield READY, then one item per change, in order. */
async function* changes<T>(
  signal: AbortSignal,
  subscribe: (push: (value: T) => void) => () => void,
  coalesce = true,
): AsyncIterable<Change<T>> {
  if (signal.aborted) return
  const queue = new ChangeQueue<T>(coalesce)
  const unsubscribe = subscribe(value => { queue.push(value) })
  const abort = (): void => { queue.close() }
  signal.addEventListener('abort', abort, { once: true })
  try {
    yield READY
    while (true) {
      const value = await queue.next(signal)
      if (value === undefined) return
      yield value
    }
  } finally {
    signal.removeEventListener('abort', abort)
    unsubscribe()
  }
}

/**
 * Subscribe first, yield the session's selection now, then one item per real
 * change of that session, in order and without coalescing.
 */
export async function* selectionStream(
  sessionId: string,
  signal: AbortSignal,
  subscribe: (listener: (sessionId: string, current: RuntimeId | null) => void) => () => void,
  /** The session's selection now, read in the same synchronous step as the subscribe. */
  current: () => RuntimeId | null,
): AsyncIterable<SelectionChanged> {
  if (signal.aborted) return
  const queue = new ChangeQueue<RuntimeId | null>(false)
  // Only this session's own changes: another session's select or stop is not
  // this one's event, and an unchanged value never arrives.
  const unsubscribe = subscribe((changed, next) => { if (changed === sessionId) queue.push(next) })
  // The ready value is captured before the generator suspends: reading it after
  // the first pull could report a selection that changed in between, so the
  // same change would arrive twice and the value before it never.
  const initial = current()
  const abort = (): void => { queue.close() }
  signal.addEventListener('abort', abort, { once: true })
  try {
    yield { v: 1, sessionId, current: initial }
    while (true) {
      const next = await queue.next(signal)
      if (next === undefined) return
      yield { v: 1, sessionId, current: next }
    }
  } finally {
    signal.removeEventListener('abort', abort)
    unsubscribe()
  }
}

/** The runtime set changed: a client re-reads its list. Not a selection event. */
export async function* runtimesStream(
  signal: AbortSignal,
  subscribe: (listener: () => void) => () => void,
): AsyncIterable<RuntimesChanged> {
  for await (const _ of changes<true>(signal, push => subscribe(() => { push(true) }))) yield { v: 1 }
}

/** The job-list stream: one item when subscribed, then one per change of any runtime's job list. */
export async function* jobsStream(
  signal: AbortSignal,
  subscribe: (listener: () => void) => () => void,
): AsyncIterable<JobsChanged> {
  for await (const _ of changes<true>(signal, push => subscribe(() => { push(true) }))) yield { v: 1 }
}
