/**
 * System prompt slots: the data shared by the host, the preset plugin and the
 * client. Browser-safe: no node imports.
 *
 * A slot is an additional section of the system prompt, either a text the
 * user pasted or a file the user named. Slots enter the system prompt only
 * when the user applies them (or once, for a new session, from the preset
 * config); the newest apply record in the session log says what is applied.
 */

/** Plugin record type of an apply; the newest one wins. */
export const PROMPT_SLOTS_EVENT = 'plugin:watt-code/prompt-slots'
/** The UTF-8 bytes of all slot contents together, separator lines excluded. */
export const SLOTS_MAX_BYTES = 65536

export const ORDER_MIN = 0
export const ORDER_MAX = 9999

/** One slot as the user (or the preset config) wrote it. `order` places it among all sections of the session. */
export type SlotInput =
  | { kind: 'text', text: string, order: number }
  | { kind: 'file', path: string, order: number }

export type RecordedSlot =
  | { kind: 'text', text: string, order: number }
  | { kind: 'file', path: string, sha256: string, bytes: number, order: number }

/** The apply record; any version other than 2 is refused on restore. */
export interface PromptSlotsRecord {
  v: 2
  slots: RecordedSlot[]
}

export type SlotIssueReason = 'not-found' | 'not-a-file' | 'too-large' | 'not-utf8' | 'empty' | 'unreadable' | 'missing-order' | 'bad-order' | 'duplicate-order'

/** An order a section may carry: an integer from ORDER_MIN to ORDER_MAX. */
export function isOrder(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= ORDER_MIN && value <= ORDER_MAX
}

export interface SlotIssue {
  index: number
  reason: SlotIssueReason
  detail: string
}

export type SlotsReply =
  | { ok: true, slots: SlotInput[], bytes: number[], total: number, stale: number[] }
  | { ok: false, error: 'invalid', issues: SlotIssue[] }
  | { ok: false, error: 'too-large', total: number, max: number }
  | { ok: false, error: 'record-unreadable' | 'auto-apply-failed', detail: string }

/** The separator line's source: the path as typed, or the literal `text`. */
export function slotSource(slot: SlotInput): string {
  return slot.kind === 'file' ? slot.path : 'text'
}

/** The separator line that opens section `index` (1-based). */
export function slotHeader(index: number, source: string): string {
  return `\n===== additional section ${String(index)}: ${source} =====\n`
}

/** What follows the fixed system prompt; '' when there are no slots. */
export function renderSlots(slots: ReadonlyArray<{ source: string, content: string }>): string {
  return slots
    .map((slot, index) => slotHeader(index + 1, slot.source) + slot.content + (slot.content.endsWith('\n') ? '' : '\n'))
    .join('')
}

function fail(message: string): never {
  throw new Error(`prompt slots: ${message}`)
}

function objectOf(value: unknown, what: string): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) fail(`${what} must be an object`)
  return value as Record<string, unknown>
}

function exactKeys(record: Record<string, unknown>, keys: readonly string[], what: string): void {
  for (const key of Object.keys(record)) if (!keys.includes(key)) fail(`${what} has an unknown key "${key}"`)
  for (const key of keys) if (!Object.hasOwn(record, key)) fail(`${what} is missing "${key}"`)
}

function arrayOf(value: unknown, what: string): unknown[] {
  if (!Array.isArray(value)) fail(`${what} must be an array`)
  return value
}

function isCount(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0
}

/**
 * A slot list from a request or the preset config. An empty text or path and a
 * missing or unusable order are left to the caller to report (an apply names
 * the row, a preset registration throws), so `order` is passed on as it came.
 */
export function parseSlotInputs(value: unknown): SlotInput[] {
  return arrayOf(value, 'slots').map((item) => {
    const slot = objectOf(item, 'slot')
    const { order, ...rest } = slot
    // A slot that came without an order goes on without the key: the parsed request must stay plain JSON for DSH's gateway.
    const carried = order === undefined ? {} : { order }
    if (slot.kind === 'text') {
      exactKeys(rest, ['kind', 'text'], 'text slot')
      if (typeof slot.text !== 'string') fail('text slot text must be a string')
      return { kind: 'text', text: slot.text, ...carried } as SlotInput
    }
    if (slot.kind === 'file') {
      exactKeys(rest, ['kind', 'path'], 'file slot')
      if (typeof slot.path !== 'string') fail('file slot path must be a string')
      return { kind: 'file', path: slot.path, ...carried } as SlotInput
    }
    return fail('slot kind is unknown')
  })
}

/** A v2 apply record, or undefined for anything else (another version, a damaged shape). */
export function parseSlotsRecord(value: unknown): PromptSlotsRecord | undefined {
  try {
    const record = objectOf(value, 'record')
    exactKeys(record, ['v', 'slots'], 'record')
    if (record.v !== 2) return undefined
    const slots = arrayOf(record.slots, 'record slots').map((item): RecordedSlot => {
      const slot = objectOf(item, 'recorded slot')
      if (!isOrder(slot.order)) fail('recorded slot order is malformed')
      if (slot.kind === 'text') {
        exactKeys(slot, ['kind', 'text', 'order'], 'recorded text slot')
        if (typeof slot.text !== 'string') fail('recorded text must be a string')
        return { kind: 'text', text: slot.text, order: slot.order }
      }
      exactKeys(slot, ['kind', 'path', 'sha256', 'bytes', 'order'], 'recorded file slot')
      if (slot.kind !== 'file' || typeof slot.path !== 'string' || typeof slot.sha256 !== 'string' || !isCount(slot.bytes)) {
        fail('recorded file slot is malformed')
      }
      return { kind: 'file', path: slot.path, sha256: slot.sha256, bytes: slot.bytes, order: slot.order }
    })
    return { v: 2, slots }
  } catch {
    return undefined
  }
}

const ISSUE_REASONS: readonly string[] = ['not-found', 'not-a-file', 'too-large', 'not-utf8', 'empty', 'unreadable', 'missing-order', 'bad-order', 'duplicate-order']

export function parseSlotsReply(value: unknown): SlotsReply {
  const reply = objectOf(value, 'slots reply')
  if (reply.ok === true) {
    exactKeys(reply, ['ok', 'slots', 'bytes', 'total', 'stale'], 'slots reply')
    const bytes = arrayOf(reply.bytes, 'slots bytes')
    const stale = arrayOf(reply.stale, 'slots stale')
    if (!bytes.every(isCount) || !stale.every(isCount) || !isCount(reply.total)) fail('slots reply counts are malformed')
    return { ok: true, slots: parseSlotInputs(reply.slots), bytes, total: reply.total, stale }
  }
  if (reply.ok !== false) fail('slots reply ok must be a boolean')
  switch (reply.error) {
    case 'invalid': {
      exactKeys(reply, ['ok', 'error', 'issues'], 'invalid slots reply')
      const issues = arrayOf(reply.issues, 'slot issues').map((item) => {
        const issue = objectOf(item, 'slot issue')
        exactKeys(issue, ['index', 'reason', 'detail'], 'slot issue')
        if (!isCount(issue.index) || !ISSUE_REASONS.includes(issue.reason as string) || typeof issue.detail !== 'string') {
          fail('slot issue is malformed')
        }
        return issue as unknown as SlotIssue
      })
      return { ok: false, error: 'invalid', issues }
    }
    case 'too-large':
      exactKeys(reply, ['ok', 'error', 'total', 'max'], 'too-large slots reply')
      if (!isCount(reply.total) || !isCount(reply.max)) fail('too-large slots reply counts are malformed')
      return { ok: false, error: 'too-large', total: reply.total, max: reply.max }
    case 'record-unreadable':
    case 'auto-apply-failed':
      exactKeys(reply, ['ok', 'error', 'detail'], 'slots error reply')
      if (typeof reply.detail !== 'string') fail('slots error detail must be a string')
      return { ok: false, error: reply.error, detail: reply.detail }
    default:
      return fail('slots reply error is unknown')
  }
}
