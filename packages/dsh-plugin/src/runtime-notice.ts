/**
 * Fixed runtime notices: the only non-tool messages this feature adds to the
 * model's context. Each carries strict JSON plus one fixed Chinese sentence;
 * arbitrary text never enters the template.
 */

import type { Notice } from './runtime-protocol.js'
import {
  NOTICE_HEADER,
  NOTICE_LIMIT_BYTES,
  NOTICE_SOURCE_KIND,
  ProtocolError,
  parseNotice,
  utf8Bytes,
} from './runtime-protocol.js'

export const SELECTED_TEXT = 'A new runtime was selected; its variables start empty. Code files are not affected.'
export const SWITCHED_TEXT = 'Switched to a new runtime; all old variables are discarded. Code files are not affected.'
export const CRASHED_TEXT = 'The previous runtime died and the selection was cleared. Code files are not affected.'
/** Kept for a notice queued before R7; an explicit stop no longer queues one. */
export const STOPPED_TEXT = 'The previous runtime was stopped and the selection was cleared; its variables are lost. Code files are not affected.'

/** The fixed explanation for one notice reason. */
export function noticeText(notice: Notice): string {
  switch (notice.reason) {
    case 'selected': return SELECTED_TEXT
    case 'switched': return SWITCHED_TEXT
    case 'crashed': return CRASHED_TEXT
    case 'stopped': return STOPPED_TEXT
  }
}

/** Render the one text block a notice contributes to the session log. */
export function renderNotice(notice: Notice): string {
  const text = `${NOTICE_HEADER}\n${JSON.stringify(notice)}\n${noticeText(notice)}`
  if (utf8Bytes(text) > NOTICE_LIMIT_BYTES) throw new ProtocolError('runtime notice exceeds its byte limit')
  return text
}

export interface UserMessageLike {
  id: string
  role: 'user'
  content: { type: 'text', text: string }[]
  source: { kind: string, form: 'notice', summary: string }
}

/** Build the logged user message DSH commits before the next model request. */
export function noticeMessage(notice: Notice): UserMessageLike {
  return {
    id: notice.id,
    role: 'user',
    content: [{ type: 'text', text: renderNotice(notice) }],
    source: { kind: NOTICE_SOURCE_KIND, form: 'notice', summary: noticeText(notice) },
  }
}

/** Parse a logged notice message back into its Notice when the header matches. */
export function parseNoticeMessage(text: string): Notice | undefined {
  if (!text.startsWith(`${NOTICE_HEADER}\n`)) return undefined
  const rest = text.slice(NOTICE_HEADER.length + 1)
  const newline = rest.indexOf('\n')
  if (newline < 0) return undefined
  try {
    const raw: unknown = JSON.parse(rest.slice(0, newline))
    return parseNotice(raw)
  } catch {
    return undefined
  }
}
