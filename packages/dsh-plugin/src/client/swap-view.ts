/**
 * The swap-out notice row (`conversation.chat.node`, key watt-code-swap): one
 * gray line saying what triggered the swap and which cycles left, collapsed by
 * default; expanded it adds how much was moved.
 */

import { createElement } from 'react'
import type { SwapNoticeData } from '../swap-definition.js'

const NEUTRAL = 'rgb(173, 178, 184)'

export function SwapNoticeView(props: { readonly node: { readonly data: SwapNoticeData } }): unknown {
  const { title, body } = props.node.data
  return createElement('details', { 'data-watt-swap-notice': '', style: { fontSize: 13, lineHeight: '24px', color: NEUTRAL } }, [
    createElement('summary', { key: 'title', style: { cursor: 'pointer' } }, title),
    createElement('div', { key: 'body', style: { padding: '2px 0 4px 14px' } }, body),
  ])
}
