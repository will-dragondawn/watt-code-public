/**
 * System prompt slots on the host: reading slot files, applying, restoring
 * from the session log, and the slot text for each step.
 *
 * Slot files are read only here, by the host, never through the runtime. The
 * runtime's code can write the project directory, so a slot file may have been
 * replaced by a symlink to a credential, a hard link or a FIFO: a file is read
 * only if it is a regular file with exactly one name, opened without following
 * a symlink or waiting on a FIFO, and its size is checked before any byte is
 * read (invariant 5). Reads are synchronous: a slot is at most 64 KiB, and the
 * restore path runs inside the system prompt section's synchronous text
 * function.
 *
 * Each step's text is composed again from the applied slots and the session's
 * copy of service instructions (prompt-sequence.ts); nothing of it is cached.
 */

import { createHash } from 'node:crypto'
import { closeSync, constants, fstatSync, openSync, readSync } from 'node:fs'
import { isAbsolute, resolve } from 'node:path'
import type { PromptSlotsRecord, RecordedSlot, SlotInput, SlotIssue, SlotIssueReason, SlotsReply } from './prompt-slots-protocol.js'
import { PROMPT_SLOTS_EVENT, SLOTS_MAX_BYTES, isOrder, parseSlotsRecord, renderSlots } from './prompt-slots-protocol.js'
import type { ResolvedSlot } from './prompt-sequence.js'
import { SEQUENCE_MESSAGES, checkSequence, composeSequence, sequenceMessage, slotWhere } from './prompt-sequence.js'
import type { RegistrationId } from './runtime-protocol.js'
import type { SessionServiceCopy } from './service-sections-protocol.js'

interface SlotEventLike {
  readonly type: string
  readonly seq: number
  readonly data?: unknown
}

export interface SlotSessionLike {
  readonly header: { readonly id: string, readonly cwd?: string }
  snapshotEvents(): readonly SlotEventLike[]
}

export type SlotFileRead =
  | { ok: true, content: string, sha256: string, bytes: number }
  | { ok: false, reason: SlotIssueReason, detail: string }

const decoder = new TextDecoder('utf-8', { fatal: true })
const encoder = new TextEncoder()

/** Read one slot file by the rules above; `cwd` resolves a relative path. */
export function readSlotFile(path: string, cwd: string | undefined): SlotFileRead {
  const refuse = (reason: SlotIssueReason, detail: string): SlotFileRead => ({ ok: false, reason, detail })
  if (path === '') return refuse('empty', 'no path given')
  if (!isAbsolute(path) && cwd === undefined) return refuse('unreadable', 'a relative path needs the session\'s project directory')
  const full = isAbsolute(path) ? path : resolve(cwd ?? '/', path)
  let fd: number
  try {
    fd = openSync(full, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK)
  } catch (error) {
    const code = (error as { code?: string }).code
    if (code === 'ENOENT' || code === 'ENOTDIR') return refuse('not-found', `${full} does not exist`)
    if (code === 'ELOOP') return refuse('not-a-file', `${full} is a symbolic link`)
    return refuse('unreadable', `${full} cannot be opened (${code ?? 'error'})`)
  }
  try {
    const stat = fstatSync(fd)
    if (stat.isDirectory()) return refuse('not-a-file', `${full} is a directory`)
    if (!stat.isFile()) return refuse('not-a-file', `${full} is not a regular file`)
    if (stat.nlink !== 1) return refuse('not-a-file', `${full} has more than one name (a hard link)`)
    if (stat.size > SLOTS_MAX_BYTES) return refuse('too-large', `${full} has ${String(stat.size)} bytes; the limit is ${String(SLOTS_MAX_BYTES)}`)
    // One byte more than the limit tells a file that grew after the stat.
    const buffer = Buffer.alloc(SLOTS_MAX_BYTES + 1)
    let length = 0
    for (;;) {
      const read = readSync(fd, buffer, length, buffer.length - length, null)
      if (read === 0) break
      length += read
      if (length > SLOTS_MAX_BYTES) return refuse('too-large', `${full} has more than ${String(SLOTS_MAX_BYTES)} bytes`)
    }
    if (length === 0) return refuse('empty', `${full} is empty`)
    const bytes = buffer.subarray(0, length)
    let content: string
    try {
      content = decoder.decode(bytes)
    } catch {
      return refuse('not-utf8', `${full} is not UTF-8 text`)
    }
    return { ok: true, content, sha256: createHash('sha256').update(bytes).digest('hex'), bytes: length }
  } catch (error) {
    return refuse('unreadable', `${full} cannot be read (${(error as { code?: string }).code ?? 'error'})`)
  } finally {
    closeSync(fd)
  }
}

type SlotsError = { error: 'record-unreadable' | 'auto-apply-failed', detail: string }

/** What one session has applied, as this host knows it. */
interface SlotsState {
  /** The applied slots, each with the content that goes into the prompt. */
  resolved: ResolvedSlot[]
  error: SlotsError | null
  /** Indexes of file slots found changed by the last check. */
  stale: number[]
}

function textOfMessage(data: unknown): string {
  const message = (data as { message?: { content?: readonly { type?: string, text?: string }[] } } | undefined)?.message
  return (message?.content ?? []).map(block => block.type === 'text' ? block.text ?? '' : '').join('')
}

/** The newest system/message with text, the one the model reads. */
function lastSystem(events: readonly SlotEventLike[]): { seq: number, text: string } | undefined {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index]
    if (event?.type !== 'system/message') continue
    const text = textOfMessage(event.data)
    if (text !== '') return { seq: event.seq, text }
  }
  return undefined
}

/** The text of the newest system/message with text, or undefined before the first request. */
export function lastSystemText(events: readonly SlotEventLike[]): string | undefined {
  return lastSystem(events)?.text
}

/** The sections of a system prompt that was sent: from the first separator line on. */
function sentSections(text: string | undefined): string {
  if (text === undefined) return ''
  const start = text.indexOf('\n===== additional section 1: ')
  return start < 0 ? '' : text.slice(start)
}

const BYTE_ORDER_MARK = Buffer.from([0xef, 0xbb, 0xbf])

const SEPARATOR = /\n===== additional section \d+: (.*) =====\n/g

/**
 * A recorded slot's content as it was sent: the bytes after a separator line
 * naming its source. A file's are taken by the recorded length and must hash
 * as recorded, with the file's byte order mark put back if it had one; a
 * text's must be the recorded text.
 */
function sentContent(slot: RecordedSlot, sent: string): string | undefined {
  const source = slot.kind === 'file' ? slot.path : 'text'
  const bytes = Buffer.from(sent, 'utf8')
  for (const match of sent.matchAll(SEPARATOR)) {
    if (match[1] !== source) continue
    const start = Buffer.byteLength(sent.slice(0, match.index + match[0].length), 'utf8')
    if (slot.kind === 'text') {
      if (sent.startsWith(slot.text, match.index + match[0].length)) return slot.text
      continue
    }
    // The record describes the file's bytes; a leading byte order mark is not sent (the decoder drops it).
    for (const mark of [Buffer.alloc(0), BYTE_ORDER_MARK]) {
      const length = slot.bytes - mark.length
      const piece = bytes.subarray(start, start + length)
      if (length >= 0 && piece.length === length && createHash('sha256').update(mark).update(piece).digest('hex') === slot.sha256) return piece.toString('utf8')
    }
  }
  return undefined
}

function inputOf(slot: RecordedSlot): SlotInput {
  return slot.kind === 'text' ? { kind: 'text', text: slot.text, order: slot.order } : { kind: 'file', path: slot.path, order: slot.order }
}

function bytesOf(slot: RecordedSlot): number {
  return slot.kind === 'text' ? encoder.encode(slot.text).length : slot.bytes
}

/**
 * Per-session slots on one host. `write` appends the apply record to the
 * session log; `copiesOf` reads the session's copy of service instructions
 * (it throws when the newest record cannot be used); `isOpen` says whether a
 * registration is current and switched on for the session.
 */
export class PromptSlots {
  private readonly states = new Map<string, SlotsState>()

  constructor(
    private readonly write: (session: SlotSessionLike, record: PromptSlotsRecord) => void,
    private readonly copiesOf: (session: SlotSessionLike) => SessionServiceCopy[],
    private readonly isOpen: (sessionId: string, registrationId: RegistrationId) => boolean,
  ) {}

  /** The text after the fixed system prompt for this step. */
  slotsForStep(session: SlotSessionLike): string {
    return this.evaluate(session).text
  }

  get(session: SlotSessionLike): SlotsReply {
    const error = this.evaluate(session).error
    return error !== null ? { ok: false, ...error } : this.reply(this.stateOf(session))
  }

  /** The applied slots as recorded; none while the record cannot be read. */
  recorded(session: SlotSessionLike): RecordedSlot[] {
    return this.stateOf(session).resolved.map(slot => slot.recorded)
  }

  /** Re-hash the applied files; read only, the record is not changed. */
  check(session: SlotSessionLike): SlotsReply {
    const state = this.stateOf(session)
    const error = this.evaluate(session).error
    if (error !== null) return { ok: false, ...error }
    state.stale = state.resolved.flatMap(({ recorded }, index) => {
      if (recorded.kind !== 'file') return []
      const read = readSlotFile(recorded.path, session.header.cwd)
      return read.ok && read.sha256 === recorded.sha256 ? [] : [index]
    })
    return this.reply(state)
  }

  /**
   * Read and check every slot, then the whole sequence with the session's
   * service sections; only when all pass, write the record and use the slots
   * from the next step.
   */
  apply(session: SlotSessionLike, slots: SlotInput[]): SlotsReply {
    const issues: SlotIssue[] = []
    const resolved: ResolvedSlot[] = []
    slots.forEach((slot, index) => {
      const order: unknown = slot.order
      if (order === undefined || order === null) issues.push({ index, reason: 'missing-order', detail: SEQUENCE_MESSAGES.missingOrder(slotWhere(index)) })
      else if (!isOrder(order)) issues.push({ index, reason: 'bad-order', detail: SEQUENCE_MESSAGES.badOrder(slotWhere(index)) })
      if (slot.kind === 'text') {
        if (slot.text === '') issues.push({ index, reason: 'empty', detail: 'the text is empty' })
        resolved.push({ recorded: { kind: 'text', text: slot.text, order: slot.order }, content: slot.text })
        return
      }
      const read = readSlotFile(slot.path, session.header.cwd)
      if (!read.ok) {
        issues.push({ index, reason: read.reason, detail: read.detail })
        return
      }
      resolved.push({ recorded: { kind: 'file', path: slot.path, sha256: read.sha256, bytes: read.bytes, order: slot.order }, content: read.content })
    })
    if (issues.length > 0) return { ok: false, error: 'invalid', issues }
    const recorded = resolved.map(slot => slot.recorded)
    // A copy that cannot be read is reported by every step; an apply is checked against none.
    let copies: SessionServiceCopy[] = []
    try { copies = this.copiesOf(session) } catch { /* reported by evaluate */ }
    const problem = checkSequence(recorded, copies)
    if (problem?.kind === 'too-large') return { ok: false, error: 'too-large', total: problem.total, max: problem.max }
    if (problem?.kind === 'duplicate-order') {
      // The row to mark: the later of two slots, or the slot that meets a service section.
      const rows = recorded.flatMap((slot, index) => slot.order === problem.order ? [index] : [])
      return { ok: false, error: 'invalid', issues: [{ index: rows[1] ?? rows[0] ?? 0, reason: 'duplicate-order', detail: sequenceMessage(problem) }] }
    }
    // Stored in prompt order, so the list reads as the prompt does; a refusal above names rows as submitted.
    resolved.sort((left, right) => left.recorded.order - right.recorded.order)
    this.write(session, { v: 2, slots: resolved.map(slot => slot.recorded) })
    const state: SlotsState = { resolved, error: null, stale: [] }
    this.states.set(session.header.id, state)
    return this.reply(state)
  }

  /**
   * A new session's initial slots from the preset config. A session whose log
   * already holds a record or a sent system prompt (a fork, a resume) keeps
   * what its log says. A failure splices no slots and is shown until the next
   * apply; the service sections go in all the same.
   */
  autoApply(session: SlotSessionLike, slots: SlotInput[]): void {
    const events = session.snapshotEvents()
    if (slots.length === 0 || events.some(event => event.type === PROMPT_SLOTS_EVENT || event.type === 'system/message')) return
    const reply = this.apply(session, slots)
    if (reply.ok) return
    const detail = reply.error === 'invalid'
      ? reply.issues.map(issue => issue.reason.endsWith('-order') ? issue.detail : `${slotWhere(issue.index)}: ${issue.detail}`).join('; ')
      : reply.error === 'too-large'
        ? SEQUENCE_MESSAGES.tooLarge(reply.total, reply.max)
        : reply.detail
    this.states.set(session.header.id, { resolved: [], stale: [], error: { error: 'auto-apply-failed', detail } })
  }

  /**
   * This step's sections and what is wrong, if anything. An unreadable record
   * or a sequence that no longer passes keeps sending what was sent last.
   */
  private evaluate(session: SlotSessionLike): { text: string, error: SlotsError | null } {
    const state = this.stateOf(session)
    const keep = (error: SlotsError): { text: string, error: SlotsError } => ({ text: sentSections(lastSystemText(session.snapshotEvents())), error })
    if (state.error?.error === 'record-unreadable') return keep(state.error)
    let copies: SessionServiceCopy[]
    try {
      copies = this.copiesOf(session)
    } catch (error) {
      return keep({ error: 'record-unreadable', detail: error instanceof Error ? error.message : 'the service sections record cannot be read' })
    }
    const problem = checkSequence(state.resolved.map(slot => slot.recorded), copies)
    if (problem !== null) return keep({ error: 'record-unreadable', detail: sequenceMessage(problem) })
    return { text: renderSlots(composeSequence(state.resolved, copies, id => this.isOpen(session.header.id, id))), error: state.error }
  }

  private reply(state: SlotsState): SlotsReply {
    if (state.error !== null) return { ok: false, ...state.error }
    const bytes = state.resolved.map(slot => bytesOf(slot.recorded))
    return { ok: true, slots: state.resolved.map(slot => inputOf(slot.recorded)), bytes, total: bytes.reduce((sum, value) => sum + value, 0), stale: state.stale }
  }

  private stateOf(session: SlotSessionLike): SlotsState {
    const known = this.states.get(session.header.id)
    if (known !== undefined) return known
    const state = restore(session)
    this.states.set(session.header.id, state)
    return state
  }
}

/**
 * The session's slots from its log (a host restart, a fork, a reopened
 * session). Slots already sent come back from the sent system prompt, section
 * by section, not from the files; slots applied but not yet sent are re-read
 * and must hash as recorded. Any failure is reported, and the steps keep
 * sending what was sent last.
 */
function restore(session: SlotSessionLike): SlotsState {
  const events = session.snapshotEvents()
  const recordEvent = [...events].reverse().find(event => event.type === PROMPT_SLOTS_EVENT)
  const system = lastSystem(events)
  if (recordEvent === undefined) return { resolved: [], error: null, stale: [] }
  const failed = (detail: string): SlotsState => ({ resolved: [], stale: [], error: { error: 'record-unreadable', detail } })
  const record = parseSlotsRecord(recordEvent.data)
  if (record === undefined) {
    const version = (recordEvent.data as { v?: unknown } | undefined)?.v
    return failed(version === 2 ? 'the newest prompt slots record is damaged' : `the newest prompt slots record has version ${version === undefined ? 'none' : JSON.stringify(version)}, not 2`)
  }
  const resolved: ResolvedSlot[] = []
  for (const slot of record.slots) {
    if (system !== undefined && recordEvent.seq < system.seq) {
      const content = sentContent(slot, system.text)
      if (content === undefined) return failed('the sent system prompt does not hold the recorded sections')
      resolved.push({ recorded: slot, content })
    } else if (slot.kind === 'text') {
      resolved.push({ recorded: slot, content: slot.text })
    } else {
      const read = readSlotFile(slot.path, session.header.cwd)
      if (!read.ok) return failed(`${slot.path} was applied but not sent before a restart, and now: ${read.detail}`)
      if (read.sha256 !== slot.sha256) return failed(`${slot.path} changed after it was applied and before it was sent`)
      resolved.push({ recorded: slot, content: read.content })
    }
  }
  return { resolved, error: null, stale: [] }
}
