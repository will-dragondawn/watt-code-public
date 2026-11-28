/**
 * The panel's batch binding, as a function: one checked session at a time, so a
 * row that cannot be bound neither blocks the others nor duplicates work.
 * @module
 */

/** One session's line in the list the panel re-reads before binding. */
export interface BatchRow {
  readonly sessionId: string
  /** The runtime the session is bound to right now, or null when it has none. */
  readonly current: string | null
}

/** What one session's own bind came back with (`bindSession` in the panel). */
export interface BatchBindResult {
  /** The bind displaced a runtime instead of selecting a fresh one. */
  readonly displaced?: boolean
  readonly error?: string
  readonly runtimeId?: string
}

/** What the batch produced: one result line per checked session, in order. */
export interface BatchOutcome {
  readonly results: Record<string, string>
  /** The list itself failed; nothing was bound and the checks stay. */
  readonly listError?: string
}

/** The runtime id as the panel shows it: the first eight characters after `rt1_`. */
export function shortId(id: string): string {
  return id.slice(4, 12)
}

/**
 * Bind every checked session, one by one.
 *
 * The list is read again first: a checked row may have been bound in another
 * window since the panel loaded it, and creating a runtime for it would leave a
 * process nobody uses - it is reported as skipped instead. Any other failure is
 * reported on its own row and never stops the rest.
 */
export async function bindSessions(options: {
  readonly ids: readonly string[]
  readonly outcome: Record<string, string>
  readonly list: () => Promise<{ readonly ok: boolean, readonly value?: unknown, readonly code?: string, readonly message?: string }>
  readonly bind: (sessionId: string) => Promise<BatchBindResult>
  readonly onProgress?: (results: Record<string, string>) => void
}): Promise<BatchOutcome> {
  // Nothing chosen: no list read, no bind - cancelling must not reach the host.
  if (options.ids.length === 0) return { results: { ...options.outcome } }
  const listing = await options.list()
  if (!listing.ok) {
    // The list is unknown, not empty: binding would guess.
    return { results: { ...options.outcome }, listError: `${listing.code ?? 'ERROR'}: ${listing.message ?? 'unknown error'}` }
  }
  const rows = (listing.value ?? []) as BatchRow[]
  const byId = new Map(rows.map(row => [row.sessionId, row]))
  const results: Record<string, string> = { ...options.outcome }
  for (const sessionId of options.ids) {
    const row = byId.get(sessionId)
    // One message: the row cannot be bound now (someone bound it, or it is gone).
    if (row === undefined || row.current !== null) {
      results[sessionId] = 'skipped: not bindable'
      options.onProgress?.({ ...results })
      continue
    }
    const bound = await options.bind(sessionId)
    results[sessionId] = bound.displaced === true
      ? `skipped: not bindable${bound.error === undefined ? '' : `; ${bound.error}`}`
      : bound.error ?? `selected ${shortId(bound.runtimeId ?? '')}`
    options.onProgress?.({ ...results })
  }
  return { results }
}
