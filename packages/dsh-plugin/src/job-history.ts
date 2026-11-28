/**
 * Past background jobs of one runtime, for the panel: the runtime's jobs.jsonl
 * index (one line when a job starts, one when it ends) and each job's lines in
 * commands.log. Both files live in the runtime directory and outlive the
 * runtime, so a dead runtime's jobs stay findable. Read by the host directly,
 * like runtime.jsonl.
 */

import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import type { JobHistoryPage, JobId, JobLogPage, JobRecord } from './runtime-protocol.js'
import { CALL_JOB_ENDINGS, COMMAND_JOB_ENDINGS, LOG_PAGE_LIMIT_BYTES, ProtocolError, isJobId, utf8Bytes } from './runtime-protocol.js'

export const JOB_INDEX_FILE = 'jobs.jsonl'
export const COMMANDS_LOG_FILE = 'commands.log'
const COMMANDS_LOG_ROTATED_FILE = 'commands.log.1'
/** Jobs per history page: a runtime may have run very many. */
export const JOB_HISTORY_PAGE = 50

function offsetOf(cursor: string | null): number {
  if (cursor === null) return 0
  if (!/^\d+$/.test(cursor)) throw new ProtocolError('the cursor is malformed')
  return Number(cursor)
}

function optionalString(value: unknown): string | null {
  return typeof value === 'string' ? value : null
}

/** All jobs in the index, newest start first; a job without an end line is still running (or lost with its runtime). */
function readIndex(dir: string): JobRecord[] {
  const path = join(dir, JOB_INDEX_FILE)
  if (!existsSync(path)) return []
  const jobs = new Map<string, JobRecord>()
  for (const line of readFileSync(path, 'utf8').split('\n')) {
    if (line.trim() === '') continue
    let raw: Record<string, unknown>
    try {
      raw = JSON.parse(line) as Record<string, unknown>
    } catch {
      throw new ProtocolError('the job index contains a malformed line')
    }
    if (raw.v !== 1 || !isJobId(raw.id)) throw new ProtocolError('the job index contains an unknown record')
    if (raw.event === 'start' && raw.kind === 'call') {
      jobs.set(raw.id, {
        kind: 'call',
        id: raw.id,
        args: optionalString(raw.args) ?? '',
        purpose: optionalString(raw.purpose) ?? '',
        executionId: optionalString(raw.executionId),
        startedAt: optionalString(raw.startedAt) ?? '',
        endedAt: null,
        ending: null,
      })
    } else if (raw.event === 'start') {
      // A start line without a kind is a command job (the only kind before background calls).
      if (raw.kind !== undefined) throw new ProtocolError('the job index has an unknown kind')
      jobs.set(raw.id, {
        id: raw.id,
        args: optionalString(raw.args) ?? '',
        purpose: optionalString(raw.purpose) ?? '',
        cwd: optionalString(raw.cwd) ?? '',
        executionId: optionalString(raw.executionId),
        startedAt: optionalString(raw.startedAt) ?? '',
        endedAt: null,
        ending: null,
        returncode: null,
      })
    } else if (raw.event === 'end') {
      const job = jobs.get(raw.id)
      if (job === undefined) continue
      const endings: readonly unknown[] = 'kind' in job ? CALL_JOB_ENDINGS : COMMAND_JOB_ENDINGS
      if (!endings.includes(raw.ending)) throw new ProtocolError('the job index has an unknown ending')
      job.ending = raw.ending as never
      job.endedAt = optionalString(raw.endedAt)
      if (!('kind' in job)) job.returncode = typeof raw.returncode === 'number' ? raw.returncode : null
    } else {
      throw new ProtocolError('the job index has an unknown event')
    }
  }
  return [...jobs.values()].reverse()
}

/**
 * One page of jobs, newest first. The cursor is the id of the previous page's
 * last job, so jobs started while someone pages do not shift later pages.
 */
export function readJobHistory(dir: string, cursor: string | null): JobHistoryPage {
  const all = readIndex(dir)
  let start = 0
  if (cursor !== null) {
    const after = isJobId(cursor) ? all.findIndex(job => job.id === cursor) : -1
    if (after < 0) throw new ProtocolError('the cursor is not a job in this history')
    start = after + 1
  }
  const jobs = all.slice(start, start + JOB_HISTORY_PAGE)
  const last = jobs.at(-1)
  return { jobs, nextCursor: last !== undefined && start + jobs.length < all.length ? last.id : null }
}

/**
 * One job's lines from commands.log (the rotated file first, so lines stay in
 * write order). A page holds up to LOG_PAGE_LIMIT_BYTES; the cursor counts the
 * job's lines already returned. Lines rotated out of both files are gone.
 */
export function readJobLog(dir: string, jobId: JobId, cursor: string | null): JobLogPage {
  const marker = ` ${jobId} `
  const lines: string[] = []
  for (const name of [COMMANDS_LOG_ROTATED_FILE, COMMANDS_LOG_FILE]) {
    const path = join(dir, name)
    if (!existsSync(path)) continue
    for (const line of readFileSync(path, 'utf8').split('\n')) {
      // `<time> <command id> <execution id> <event>`: the id is the second field.
      const first = line.indexOf(' ')
      if (first >= 0 && line.startsWith(marker, first)) lines.push(line)
    }
  }
  const offset = offsetOf(cursor)
  const page: string[] = []
  let used = 0
  for (const line of lines.slice(offset)) {
    const bytes = utf8Bytes(line) + 1
    if (page.length > 0 && used + bytes > LOG_PAGE_LIMIT_BYTES) break
    page.push(line)
    used += bytes
  }
  const next = offset + page.length
  return { lines: page, nextCursor: next < lines.length ? String(next) : null }
}
