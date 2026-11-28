/**
 * Bounded log storage on the host side.
 *
 * The runtime owns `runtime.jsonl`; the launcher owns `launcher.jsonl` and
 * stops appending at its own cap (with a full marker), so the two writers never
 * share a file. The panel reads pages through a cursor that pins one file
 * generation and a byte offset; a rotated file invalidates the cursor instead
 * of silently returning the wrong bytes.
 */

import { closeSync, constants, existsSync, openSync, readSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { openPlainFile } from './host-file.js'
import type { ExecutionId, LogPage, LogRecord, RuntimeId } from './runtime-protocol.js'
import {
  LAUNCHER_LOG_LIMIT_BYTES,
  LOG_PAGE_LIMIT_BYTES,
  ProtocolError,
  parseLogRecord,
  utf8Bytes,
} from './runtime-protocol.js'

export const RUNTIME_LOG_FILE = 'runtime.jsonl'
export const RUNTIME_LOG_PREVIOUS_FILE = 'runtime.previous.jsonl'
export const LAUNCHER_LOG_FILE = 'launcher.jsonl'
const READ_CHUNK_BYTES = 16 * 1024
const LAUNCHER_FULL_MARKER = '[launcher log full]\n'

interface Cursor {
  file: 'current' | 'previous'
  identity: string
  offset: number
}

function encodeCursor(cursor: Cursor): string {
  return `w1:${Buffer.from(JSON.stringify(cursor), 'utf8').toString('base64url')}`
}

function decodeCursor(value: string): Cursor {
  if (!value.startsWith('w1:')) throw new ProtocolError('log cursor is not recognized')
  let parsed: unknown
  try {
    parsed = JSON.parse(Buffer.from(value.slice(3), 'base64url').toString('utf8'))
  } catch {
    throw new ProtocolError('log cursor is not recognized')
  }
  if (typeof parsed !== 'object' || parsed === null) throw new ProtocolError('log cursor is not recognized')
  const record = parsed as Record<string, unknown>
  if (record.file !== 'current' && record.file !== 'previous') throw new ProtocolError('log cursor file is unknown')
  if (typeof record.identity !== 'string' || record.identity === '') throw new ProtocolError('log cursor identity is unknown')
  if (typeof record.offset !== 'number' || !Number.isSafeInteger(record.offset) || record.offset < 0) {
    throw new ProtocolError('log cursor offset is unknown')
  }
  return { file: record.file, identity: record.identity, offset: record.offset }
}

function fileIdentity(path: string): string {
  const info = statSync(path)
  return `${String(info.dev)}:${String(info.ino)}:${String(info.birthtimeMs)}`
}

function runtimeLogPath(dir: string, file: 'current' | 'previous'): string {
  return join(dir, file === 'current' ? RUNTIME_LOG_FILE : RUNTIME_LOG_PREVIOUS_FILE)
}

/**
 * Read from `offset` until at least one complete line is in hand: a record
 * can exceed READ_CHUNK_BYTES once JSON escaping grows its text (a tab is
 * two bytes escaped), so the window doubles until it holds a newline or
 * reaches the end of the file.
 */
function readLines(path: string, offset: number, size: number): string {
  let length = Math.min(READ_CHUNK_BYTES, size - offset)
  for (;;) {
    const chunk = readChunk(path, offset, length)
    if (chunk.includes('\n') || offset + length >= size) return chunk
    length = Math.min(length * 2, size - offset)
  }
}

function readChunk(path: string, offset: number, length: number): string {
  const fd = openSync(path, 'r')
  try {
    const buffer = Buffer.alloc(length)
    const read = readSync(fd, buffer, 0, length, offset)
    return buffer.subarray(0, read).toString('utf8')
  } finally {
    closeSync(fd)
  }
}

/**
 * Read one page of runtime JSONL records for a runtime directory.
 * @param dir - the runtime's own directory.
 * @param runtimeId - identity stamped on every record.
 * @param executionId - filter, or null for lifecycle records only.
 * @param cursor - continuation from a previous page.
 */
export function readRuntimeLogPage(
  dir: string,
  runtimeId: RuntimeId,
  executionId: ExecutionId | null,
  cursor: string | null,
): LogPage {
  const parsedCursor = cursor === null ? null : decodeCursor(cursor)
  // A fresh query starts at the oldest retained file (previous, when present),
  // so the first page covers the whole retained window in write order.
  let file: 'current' | 'previous' = parsedCursor?.file
    ?? (existsSync(runtimeLogPath(dir, 'previous')) ? 'previous' : 'current')
  let offset = parsedCursor?.offset ?? 0
  if (parsedCursor !== null && parsedCursor.identity !== fileIdentity(runtimeLogPath(dir, file))) {
    throw new ProtocolError('the log file rotated; refresh the log view')
  }

  const records: LogRecord[] = []
  let used = 0
  for (;;) {
    const path = runtimeLogPath(dir, file)
    if (!existsSync(path)) {
      if (file === 'previous') {
        file = 'current'
        offset = 0
        continue
      }
      return { records, nextCursor: null }
    }
    const identity = fileIdentity(path)
    const size = statSync(path).size
    if (offset >= size) {
      if (file === 'previous') {
        file = 'current'
        offset = 0
        continue
      }
      return { records, nextCursor: null }
    }
    const chunk = readLines(path, offset, size)
    const end = chunk.lastIndexOf('\n')
    if (end < 0) {
      if (file === 'previous') {
        file = 'current'
        offset = 0
        continue
      }
      return { records, nextCursor: null }
    }
    const complete = chunk.slice(0, end + 1)
    let pageFull = false
    let lineOffset = offset
    for (const line of complete.split('\n')) {
      if (line === '') continue
      const lineBytes = utf8Bytes(line) + 1
      let record: LogRecord
      try {
        record = parseLogRecord(JSON.parse(line))
      } catch {
        throw new ProtocolError('the runtime log contains a malformed record')
      }
      if (record.runtimeId !== runtimeId) throw new ProtocolError('the runtime log record has the wrong runtime id')
      // No execution filter means every record; a filter matches that execution only.
      const matches = executionId === null || record.executionId === executionId
      if (matches) {
        if (used + lineBytes > LOG_PAGE_LIMIT_BYTES) {
          pageFull = true
          break
        }
        records.push(record)
        used += lineBytes
      }
      lineOffset += lineBytes
    }
    // The next page resumes at the first record this page did not return.
    if (pageFull) return { records, nextCursor: encodeCursor({ file, identity, offset: lineOffset }) }
    offset += Buffer.byteLength(complete, 'utf8')
    if (used >= LOG_PAGE_LIMIT_BYTES) {
      return { records, nextCursor: encodeCursor({ file, identity, offset }) }
    }
  }
}

/** Host-owned launcher log for one runtime directory. */
export class LauncherLog {
  private readonly path: string
  private queue: Promise<unknown> = Promise.resolve()
  private full = false

  constructor(private readonly dir: string) {
    this.path = join(dir, LAUNCHER_LOG_FILE)
  }

  /** Append one bounded chunk; once the cap is reached only the marker is kept. */
  append(runtimeId: RuntimeId, text: string): Promise<void> {
    const job = this.queue.then(async () => {
      if (this.full || text === '') return
      // The runtime can write in this directory: a log name that is not a
      // plain file is left alone and the text is dropped.
      let file
      try {
        file = await openPlainFile(this.path, constants.O_WRONLY | constants.O_APPEND | constants.O_CREAT, 0o600)
      } catch {
        return
      }
      try {
        const size = (await file.stat()).size
        if (size >= LAUNCHER_LOG_LIMIT_BYTES) {
          this.full = true
          return
        }
        const available = LAUNCHER_LOG_LIMIT_BYTES - size
        let payload = text
        if (utf8Bytes(payload) > available) {
          const marker = LAUNCHER_FULL_MARKER
          const markerBytes = utf8Bytes(marker)
          payload = markerBytes <= available
            ? `${payload.slice(0, Math.max(0, available - markerBytes))}${marker}`
            : ''
          this.full = true
        }
        if (payload !== '') {
          const record = JSON.stringify({
            v: 1,
            time: new Date().toISOString(),
            runtimeId,
            executionId: null,
            kind: 'stderr',
            text: payload,
          })
          await file.appendFile(`${record}\n`, 'utf8')
        }
      } finally {
        await file.close()
      }
    })
    this.queue = job.then(() => undefined, () => undefined)
    return job
  }
}

/** Read one page of the host-owned launcher log. */
export function readLauncherLogPage(dir: string, workspaceRuntimeId: RuntimeId, cursor: string | null): LogPage {
  const path = join(dir, LAUNCHER_LOG_FILE)
  if (!existsSync(path)) return { records: [], nextCursor: null }
  const parsedCursor = cursor === null ? null : decodeCursor(cursor)
  const identity = fileIdentity(path)
  if (parsedCursor !== null && parsedCursor.identity !== identity) {
    throw new ProtocolError('the launcher log rotated; refresh the log view')
  }
  const size = statSync(path).size
  const offsetStart = parsedCursor?.offset ?? 0
  let offset = offsetStart
  const records: LogRecord[] = []
  let used = 0
  while (offset < size) {
    const chunk = readLines(path, offset, size)
    const end = chunk.lastIndexOf('\n')
    if (end < 0) break
    const complete = chunk.slice(0, end + 1)
    let pageFull = false
    let lineOffset = offset
    for (const line of complete.split('\n')) {
      if (line === '') continue
      const lineBytes = utf8Bytes(line) + 1
      let record: LogRecord
      try {
        record = parseLogRecord(JSON.parse(line))
      } catch {
        throw new ProtocolError('the launcher log contains a malformed record')
      }
      if (record.runtimeId !== workspaceRuntimeId) throw new ProtocolError('the launcher log record has the wrong runtime id')
      if (used + lineBytes > LOG_PAGE_LIMIT_BYTES) {
        pageFull = true
        break
      }
      records.push(record)
      used += lineBytes
      lineOffset += lineBytes
    }
    // The next page resumes at the first record this page did not return.
    if (pageFull) return { records, nextCursor: encodeCursor({ file: 'current', identity, offset: lineOffset }) }
    offset += Buffer.byteLength(complete, 'utf8')
    if (used >= LOG_PAGE_LIMIT_BYTES) return { records, nextCursor: encodeCursor({ file: 'current', identity, offset }) }
  }
  return { records, nextCursor: null }
}

