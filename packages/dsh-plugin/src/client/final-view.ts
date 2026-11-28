/**
 * Views for `complete` and `give_up`.
 *
 * FinalNodeView draws the turn-level node (`conversation.chat.node`, key
 * watt-code-final): the turn's conclusion as markdown under a status dot and a
 * text label. finalView draws the generic tool row (`tool.call.toolview`, keyed
 * by tool name; one component for both), which only an unclaimed call reaches: one whose arguments are
 * still streaming, or an invalid one. The conclusion itself appears only in
 * the node.
 */

import { createElement } from 'react'
import { MarkdownText } from '@deepseek-ai/dsh-client-ui-primitives'
import type { FinalOutcome } from '../final-message.js'
import type { FinalNodeData } from '../final-definition.js'

/** The fields of DSH's settled tool-call block this row reads. */
interface ToolCallBlockLike {
  readonly call?: { readonly argsRaw: string } | null
}

export interface FinalViewProps {
  readonly phase: 'preparing' | 'start' | 'result'
  readonly block: ToolCallBlockLike
}

const LOOK: Record<FinalOutcome, { color: string, label: string }> = {
  complete: { color: '#22a06b', label: 'Completed' },
  give_up: { color: '#e5484d', label: 'Not completed' },
}
const NEUTRAL = 'rgb(173, 178, 184)'
const PENDING_LABEL = 'Finishing…'
const INVALID_LABEL = 'Invalid finishing call'
const MARKDOWN_LABELS = { code: { copyLabel: 'Copy', copiedLabel: 'Copied' }, footnotes: 'Footnotes' }
const monospace = 'var(--dsw-font-mono, ui-monospace, SFMono-Regular, Menlo, monospace)'

function head(color: string, label: string, labelColor: string): unknown {
  return createElement('div', {
    key: 'head',
    // Same size as DSH's other tool rows (13px / 24px).
    style: { display: 'flex', gap: 6, alignItems: 'center', fontSize: 13, lineHeight: '24px', color: labelColor },
  }, [
    createElement('span', {
      key: 'dot',
      'aria-hidden': true,
      style: { display: 'inline-block', width: 8, height: 8, borderRadius: '50%', background: color, flex: '0 0 auto' },
    }),
    createElement('span', { key: 'label' }, label),
  ])
}

function pending(): unknown {
  return createElement('div', { 'aria-label': PENDING_LABEL }, head(NEUTRAL, PENDING_LABEL, NEUTRAL))
}

export interface FinalNodeViewProps {
  readonly node: { readonly data: FinalNodeData }
}

/** The turn-level node: pending until settled, then dot, label and the full conclusion. */
export function FinalNodeView(props: FinalNodeViewProps): unknown {
  const { message, settled } = props.node.data
  if (!settled) return pending()
  const look = LOOK[message.outcome]
  return createElement('div', { 'aria-label': look.label }, [
    head(look.color, look.label, 'inherit'),
    createElement(MarkdownText, { key: 'text', text: message.text, streaming: false, labels: MARKDOWN_LABELS }),
  ])
}

/**
 * The generic tool row. A valid conclusion call is claimed by the turn-level
 * node, so a settled row here is never a conclusion: it shows the raw
 * arguments under a neutral label, never a green or red dot.
 */
export function FinalToolRow(props: FinalViewProps): unknown {
  if (props.phase !== 'result') return pending()
  return createElement('div', { 'aria-label': INVALID_LABEL }, [
    head(NEUTRAL, INVALID_LABEL, NEUTRAL),
    createElement('pre', {
      key: 'args',
      style: { fontFamily: monospace, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-word', margin: '4px 0 0', color: NEUTRAL },
    }, props.block.call?.argsRaw ?? ''),
  ])
}
