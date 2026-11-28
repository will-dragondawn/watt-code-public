import type { JobId, JobSummary, RuntimeId, RuntimeSummary, SelectionChanged } from '../runtime-protocol.js'

export interface JobsSnapshot {
  readonly runtimeId: RuntimeId
  readonly jobs: readonly JobSummary[]
}

/** Selection changes invalidate commands as well as in-flight list reads. */
export function watchComposerJobs(source: {
  readonly sessionId: string
  selection(signal: AbortSignal): AsyncIterable<SelectionChanged>
  jobs(signal: AbortSignal): AsyncIterable<unknown>
  list(): Promise<readonly RuntimeSummary[]>
  stop(runtimeId: RuntimeId, jobId: JobId): Promise<void>
  publish(snapshot: JobsSnapshot | null): void
}): { close(): void, stop(snapshot: JobsSnapshot, jobId: JobId): Promise<void> } {
  let closed = false
  let active: AbortController | undefined
  let retry: ReturnType<typeof setTimeout> | undefined
  let snapshot: JobsSnapshot | null = null
  let refresh = (): void => {}
  const pending = new Set<string>()
  const publish = (next: JobsSnapshot | null): void => {
    snapshot = next
    source.publish(next)
  }
  const connect = (): void => {
    const controller = new AbortController()
    active = controller
    const { signal } = controller
    let timer: ReturnType<typeof setTimeout> | undefined
    signal.addEventListener('abort', () => { clearTimeout(timer) }, { once: true })
    let runtimeId: RuntimeId | null = null
    let jobsReady = false
    let reading: { queued: boolean } | undefined
    refresh = (): void => {
      clearTimeout(timer)
      const id = runtimeId
      if (signal.aborted || id === null || !jobsReady) return
      if (reading !== undefined) {
        reading.queued = true
        return
      }
      const request = { queued: false }
      reading = request
      const settled = (next: JobsSnapshot | null): void => {
        if (signal.aborted || reading !== request) return
        reading = undefined
        publish(next)
        // Notifications are global; coalesce them without starving this runtime's reads.
        if (request.queued) {
          refresh()
        } else if (next === null || next.jobs.some(job => job.kind === 'call' && job.cancelling)) {
          timer = setTimeout(refresh, 1000)
        }
      }
      void source.list().then(rows => {
        const row = rows.find(item => item.id === id && item.sessionId === source.sessionId && item.state === 'in-use')
        settled(row?.availability === 'idle' || row?.availability === 'busy' ? { runtimeId: id, jobs: row.jobs } : null)
      }, () => { settled(null) })
    }
    const disconnected = (): void => {
      if (signal.aborted) return
      controller.abort()
      publish(null)
      if (!closed) retry = setTimeout(connect, 1000)
    }
    void (async () => {
      try {
        for await (const change of source.selection(signal)) {
          if (signal.aborted) break
          if (change.sessionId !== source.sessionId) continue
          if (runtimeId !== change.current) {
            reading = undefined
            runtimeId = change.current
            publish(null)
          }
          refresh()
        }
      } finally { disconnected() }
    })().catch(() => {})
    void (async () => {
      try {
        for await (const _ of source.jobs(signal)) {
          if (signal.aborted) break
          jobsReady = true
          refresh()
        }
      } finally { disconnected() }
    })().catch(() => {})
  }
  connect()
  return {
    close() {
      closed = true
      active?.abort()
      clearTimeout(retry)
      snapshot = null
    },
    async stop(expected, jobId) {
      if (closed || expected !== snapshot || !expected.jobs.some(job => job.id === jobId && !(job.kind === 'call' && job.cancelling))) return
      const key = `${expected.runtimeId}:${jobId}`
      if (pending.has(key)) return
      pending.add(key)
      const controller = active
      try {
        await source.stop(expected.runtimeId, jobId)
      } finally {
        pending.delete(key)
        if (controller === active && controller?.signal.aborted === false) refresh()
      }
    },
  }
}
