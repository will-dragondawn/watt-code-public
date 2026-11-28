/**
 * The single model-visible exit for tool results.
 *
 * `finalizeContent` runs after post-execute policies and before the content is
 * materialized into the session log, so it is the one place the result limit
 * (this execution's resultMaxBytes setting, over the model's content) is enforced. It is total: any unexpected shape becomes a fixed
 * template, never the raw value and never a thrown finalizer.
 */

import { Buffer } from 'node:buffer'
import type { CellResult, ExecutionId, RuntimeId, RuntimeSandbox } from './runtime-protocol.js'
import {
  FINAL_CONTENT_LIMIT_BYTES,
  formatRef,
  parseCellResult,
  truncateUtf8,
  utf8Bytes,
} from './runtime-protocol.js'

/** The fields of DSH's durable image reference this plugin reads; the rest is carried through untouched. */
export interface ImageAttachmentRef {
  readonly attachmentId: string
  readonly name?: string
}

export type ContentBlockLike = { type: 'text', text: string } | { type: 'image', attachment: ImageAttachmentRef }

/** One image position after settling: shown, or the reason it is not. */
export type SettledImage = { ref: ImageAttachmentRef } | { reason: string }

export interface ExecutionIdentity {
  runtimeId: RuntimeId
  executionId: ExecutionId
}

const identities = new WeakMap<object, ExecutionIdentity>()
const resultLimits = new WeakMap<object, number>()
const settledImages = new WeakMap<object, readonly SettledImage[]>()

/** Remember how one execute_code's image items settled; images[i] belongs to the i-th image item. */
export function rememberImages(exec: object, images: readonly SettledImage[]): void {
  settledImages.set(exec, images)
}

export const MODEL_REASON = 'the current model does not accept images'
export const UNKNOWN_REASON = 'could not determine whether the current model accepts images'
export const TYPE_REASON = 'not an accepted image file name (png, jpeg, webp, gif)'
export const READ_REASON = 'the file could not be read as a regular file'
export const STORE_REASON = 'the image could not be stored'

/** The line that takes the place of an image that is not shown; it counts as model content. */
export function imageNotShownText(path: string, reason: string): string {
  return `[image not shown: ${path}: ${reason}]`
}

/** Remember the result limit read when one execute_code started; later changes do not apply to it. */
export function rememberResultLimit(exec: object, resultMaxBytes: number): void {
  resultLimits.set(exec, resultMaxBytes)
}

/** Remember which execution produced one tool call, for internal-error ref checks. */
export function rememberExecution(exec: object, identity: ExecutionIdentity): void {
  identities.set(exec, identity)
}

const BUSY_TEXT = 'The previous code is still running; the runtime can be stopped in the panel.'
const INTERRUPTED_TEXT = 'This execution was interrupted; existing variables are kept.'
const NO_SELECTION_TEXT = 'Select or create a runtime first.'
const DEAD_NOT_EXECUTED_TEXT = 'The runtime has died and the selection was cleared; this code was not executed. Create and select a new runtime.'
/** runtime-permissions R6; the runtime's sandbox is one of two fixed values. */
export function permissionChangedText(sandbox: RuntimeSandbox): string {
  return `Not executed: the session's permission changed after this runtime was started. The user must create and select a new runtime, or switch the permission to ${sandbox}.`
}
const DEAD_DURING_TEXT = 'The runtime has died and the selection was cleared; this code did not finish and was not replayed. Create and select a new runtime.'
const UNAVAILABLE_TEXT = 'The runtime could not confirm its identity or did not respond (unreachable); this code was not executed. Follow the instructions in the panel.'
function unknownText(runtimeId: RuntimeId, executionId: ExecutionId): string {
  const ref = formatRef(runtimeId, executionId)
  return `The runtime did not respond: this code was sent, but whether it ran cannot be confirmed (ref: ${ref}). Do not simply retry operations with side effects; first look up the log by this ref in the runtime panel, or check the result with read-only code.`
}
const FAILED_TEXT = 'The tool failed; the result cannot be shown safely. See the runtime log.'
const FALLBACK_TEXT = 'The tool result could not be rendered; see the runtime log.'
export const UNSHOWN_TEXT = 'print(), help() and a bare expression do not reach you: use show_to_llm(value, size=<bytes>); for documentation, import inspect; show_to_llm(inspect.getdoc(obj), size=<bytes>).'

function blocks(text: string): ContentBlockLike[] {
  return [{ type: 'text', text }]
}

function internalText(runtimeId: RuntimeId, executionId: ExecutionId): string {
  const ref = formatRef(runtimeId, executionId)
  return `Runtime internal error (ref: ${ref}). Include ref: ${ref} verbatim in your give_up explanation; the log can be looked up by this ref in the runtime panel.`
}

type Piece = { text: string } | { image: ImageAttachmentRef }

/**
 * Fit the model's content into this execution's result limit. Only model
 * content counts: a model traceback (`counted`), then the text pieces in order
 * (show_to_llm lines, which Python already bounded, and not-shown image lines),
 * joined by newlines. Content over the limit is cut where the limit falls,
 * wherever that is, and one line says how much is shown. System text (the
 * interrupted line, the internal-error line, the truncation line) is not
 * counted; the truncation line is at most about 80 bytes. With `unshown`,
 * UNSHOWN_TEXT is the last line, uncounted too.
 *
 * Images take no bytes. Each cuts the text where it was called: the text
 * before it is one block, then the image. An image at or after the cut still
 * shows, after the block that carries the truncation line. Without images the
 * result is the one text block it always was.
 */
function assemble(fixed: string, pieces: readonly Piece[], counted: boolean, limit: number, unshown: boolean): ContentBlockLike[] {
  const items = pieces.flatMap(piece => 'text' in piece ? [piece.text] : [])
  const parts = counted && fixed !== '' ? [fixed, ...items] : items
  const total = parts.reduce((sum, part) => sum + utf8Bytes(part), 0) + Math.max(0, parts.length - 1)
  let content = ''
  let note = ''
  if (total <= limit) {
    content = parts.join('\n')
  } else {
    // Join only what can fit, so the cost follows the limit and not the output.
    const taken: string[] = []
    let bytes = 0
    for (const part of parts) {
      if (bytes > limit) break
      taken.push(part)
      bytes += utf8Bytes(part) + 1
    }
    content = truncateUtf8(taken.join('\n'), limit)
    note = `[truncated by execute_code: ${String(utf8Bytes(content))} of ${String(total)} bytes]`
  }
  const head = counted ? '' : fixed
  if (items.length === pieces.length) {
    return blocks([head, content, note, unshown ? UNSHOWN_TEXT : ''].filter(part => part !== '').join('\n'))
  }

  const bytes = Buffer.from(content, 'utf8')
  const out: ContentBlockLike[] = []
  // The uncounted first line rides on the first text block.
  let lead = head
  const pushText = (text: string): void => {
    const whole = [lead, text].filter(part => part !== '').join('\n')
    lead = ''
    if (whole !== '') out.push({ type: 'text', text: whole })
  }
  const late: ContentBlockLike[] = []
  let cursor = 0
  // `before` parts precede the next piece; `offset` is where they end in the joined text.
  let before = parts.length - items.length
  let offset = before === 0 ? 0 : utf8Bytes(fixed)
  for (const piece of pieces) {
    if ('text' in piece) {
      offset += utf8Bytes(piece.text) + (before === 0 ? 0 : 1)
      before += 1
      continue
    }
    const block: ContentBlockLike = { type: 'image', attachment: piece.image }
    if (note !== '' && offset >= bytes.length) {
      late.push(block)
      continue
    }
    pushText(bytes.subarray(cursor, offset).toString('utf8'))
    out.push(block)
    // Skip the newline that joined the parts on either side of the image.
    cursor = Math.min(bytes.length, offset + (before > 0 && before < parts.length ? 1 : 0))
  }
  pushText([bytes.subarray(cursor).toString('utf8'), note].filter(part => part !== '').join('\n'))
  out.push(...late)
  if (unshown) {
    const last = out.at(-1)
    if (last?.type === 'text') last.text = `${last.text}\n${UNSHOWN_TEXT}`
    else out.push({ type: 'text', text: UNSHOWN_TEXT })
  }
  return out
}

/** Render one successful CellResult (or a validated failure shape). */
export function renderCellResult(exec: object, value: unknown): ContentBlockLike[] {
  let result: CellResult
  try {
    result = parseCellResult(value)
  } catch {
    return blocks(FAILED_TEXT)
  }
  const settled = settledImages.get(exec) ?? []
  let image = 0
  const items = result.outputs.map((item): Piece => {
    if ('text' in item) return item
    // execute settles every image item; one it did not reach is not shown.
    const outcome = settled[image] ?? { reason: STORE_REASON }
    image += 1
    return 'ref' in outcome ? { image: outcome.ref } : { text: imageNotShownText(item.image, outcome.reason) }
  })
  const limit = resultLimits.get(exec) ?? FINAL_CONTENT_LIMIT_BYTES
  const unshown = result.unshown === true
  switch (result.outcome.kind) {
    case 'ok':
      return assemble('', items, false, limit, unshown)
    case 'interrupted':
      return assemble(INTERRUPTED_TEXT, items, false, limit, unshown)
    case 'busy':
      return blocks(BUSY_TEXT)
    case 'no_selection':
      return blocks(NO_SELECTION_TEXT)
    case 'runtime_unavailable':
      return blocks(UNAVAILABLE_TEXT)
    case 'result_unknown':
      return blocks(unknownText(result.outcome.runtimeId, result.outcome.executionId))
    case 'dead_not_executed':
      return blocks(DEAD_NOT_EXECUTED_TEXT)
    case 'permission_changed':
      return blocks(permissionChangedText(result.outcome.sandbox))
    case 'dead_during_execution':
      return blocks(DEAD_DURING_TEXT)
    case 'model_error':
      return assemble(result.outcome.traceback, items, true, limit, unshown)
    case 'internal_error': {
      const known = identities.get(exec)
      if (known === undefined
        || known.runtimeId !== result.outcome.runtimeId
        || known.executionId !== result.outcome.executionId) {
        return blocks(FALLBACK_TEXT)
      }
      return assemble(internalText(result.outcome.runtimeId, result.outcome.executionId), items, false, limit, false)
    }
  }
}

/** Cap complete/give_up text to the fixed 2048-byte budget (not the adjustable limit). */
export function capPlainText(value: unknown): ContentBlockLike[] {
  if (typeof value !== 'string') return blocks(FAILED_TEXT)
  if (utf8Bytes(value) <= FINAL_CONTENT_LIMIT_BYTES) return blocks(value)
  const marker = '\n[truncated]'
  return blocks(`${truncateUtf8(value, FINAL_CONTENT_LIMIT_BYTES - utf8Bytes(marker))}${marker}`)
}

/** Total, non-throwing finalizer for execute_code. */
export function finalizeContent(exec: Readonly<{ readonly name?: string }>, result: Readonly<{ readonly isError?: boolean, readonly value?: unknown }>): ContentBlockLike[] {
  try {
    if (result.isError === true) return blocks(FAILED_TEXT)
    return renderCellResult(exec, result.value)
  } catch {
    return blocks(FALLBACK_TEXT)
  }
}
