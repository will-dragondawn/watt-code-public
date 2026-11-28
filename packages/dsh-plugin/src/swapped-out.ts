/**
 * The swapped-out file: the original text of every cycle this plugin has
 * swapped out, as one plain file in the runtime's directory. It is derived
 * from the session log alone and rewritten whole whenever its first line no
 * longer names the log's latest swap, so there is no state to reconcile after
 * a restart, a runtime change or a deleted file.
 */

import { constants } from 'node:fs'
import { rename, rm } from 'node:fs/promises'
import { join } from 'node:path'
import { openPlainFile } from './host-file.js'
import type { SessionEventLike } from './swap-ledger.js'
import { foldLedger, recordOf, userSourceKind } from './swap-ledger.js'

export const SWAPPED_OUT_FILE = 'swapped-out.txt'

/** The file's first line for a log whose latest swap by this plugin is at `lastSwapSeq`. */
export function swappedOutHeader(lastSwapSeq: number): string {
  return `swapped-out messages through event ${lastSwapSeq}`
}

function messageHeader(event: SessionEventLike, message: Record<string, unknown>): string {
  if (event.type === 'assistant/message') return '--- assistant ---'
  if (event.type === 'tool/result') return message.isError === true ? '--- tool (error) ---' : '--- tool ---'
  const kind = userSourceKind(event)
  return kind === undefined || kind === 'user' ? '--- user ---' : `--- user (${kind}) ---`
}

/** A tool call's arguments: the string itself when they are a JSON object with exactly one string field. */
function callText(raw: string): string {
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return raw
  }
  const values = Object.values(recordOf(parsed))
  const only = values[0]
  return values.length === 1 && typeof only === 'string' ? only : raw
}

function blockParts(block: Record<string, unknown>): string[] {
  const text = typeof block.text === 'string' ? block.text : ''
  if (block.type === 'text') return [text]
  if (block.type === 'reasoning') return ['[reasoning]', text]
  if (block.type === 'tool-call') return [`[call ${String(block.name)}]`, callText(typeof block.arguments === 'string' ? block.arguments : '')]
  return [`[${String(block.type)}]`]
}

/** The whole file text for this log; undefined when the log holds no swap by this plugin. */
export function renderSwappedOut(events: readonly SessionEventLike[]): string | undefined {
  const ledger = foldLedger(events)
  if (ledger.lastSwapSeq === null) return undefined
  const bySeq = new Map(events.map(event => [event.seq, event]))
  const parts = [swappedOutHeader(ledger.lastSwapSeq)]
  for (const cycle of ledger.cycles) {
    if (!cycle.swapped) continue
    parts.push(`===== cycle ${String(cycle.index).padStart(6, '0')} =====`)
    for (const seq of cycle.seqs) {
      const event = bySeq.get(seq)
      if (event === undefined) continue
      const data = recordOf(event.data)
      const message = event.type === 'user/message' ? data : recordOf(data.message)
      parts.push(messageHeader(event, message))
      if (!Array.isArray(message.content)) continue
      for (const block of message.content) parts.push(...blockParts(recordOf(block)))
    }
  }
  return parts.filter(part => part !== '').map(part => part.endsWith('\n') ? part : `${part}\n`).join('')
}

/**
 * The file's first line without its newline; undefined when there is no such
 * file or the name is not a plain file (the rewrite then replaces the name).
 */
async function firstLine(path: string): Promise<string | undefined> {
  let file
  try {
    file = await openPlainFile(path, constants.O_RDONLY)
  } catch {
    return undefined
  }
  try {
    // Longer than any header this plugin writes.
    const { buffer, bytesRead } = await file.read(Buffer.alloc(128), 0, 128, 0)
    const line = buffer.subarray(0, bytesRead).toString('utf8')
    const end = line.indexOf('\n')
    return end < 0 ? line : line.slice(0, end)
  } finally {
    await file.close()
  }
}

/**
 * Bring `<dir>/swapped-out.txt` up to date with the log. Resolves to null when
 * the file is current, was rewritten, or the log holds no swap; resolves to a
 * one-line reason when the check or the write failed. Never throws.
 */
export async function syncSwappedOut(events: readonly SessionEventLike[], dir: string): Promise<string | null> {
  try {
    const lastSwapSeq = foldLedger(events).lastSwapSeq
    if (lastSwapSeq === null) return null
    const path = join(dir, SWAPPED_OUT_FILE)
    if (await firstLine(path) === swappedOutHeader(lastSwapSeq)) return null
    // The staleness check reads the first line only, so the file must never be
    // seen half-written: write beside it, then rename over it. The temporary
    // file is created anew, so the text never goes through a name the runtime
    // put there; the rename replaces whatever holds the final name.
    const text = renderSwappedOut(events) ?? ''
    const temporary = `${path}.tmp`
    await rm(temporary, { force: true })
    const file = await openPlainFile(temporary, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL)
    try {
      await file.writeFile(text, 'utf8')
    } finally {
      await file.close()
    }
    await rename(temporary, path)
    return null
  } catch (error) {
    return `${SWAPPED_OUT_FILE}: ${error instanceof Error ? error.message : String(error)}`.replaceAll('\n', ' ')
  }
}
