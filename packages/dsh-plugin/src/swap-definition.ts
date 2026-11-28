/**
 * The conversation notice for a swap-out: one collapsed line where the swap
 * happened, for the human only. The conversation a person reads does not
 * change when cycles leave the model's context, so without this line nobody
 * could tell from where the model no longer sees the earlier text.
 *
 * Pure data, like final-definition.ts. It claims this plugin's replacement
 * `user/message` events by the log event itself, so the node stays where the
 * swap happened after a later swap replaced that placeholder again. The
 * placeholders of one swap share an id prefix and fold into one node. What the
 * node says is the summary the host wrote with the swap (swapSummary): the
 * trigger and the cycles on its first line, the amount below.
 */

import { SWAP_SOURCE_KIND } from './swap.js'

export const SWAP_NODE_KIND = 'watt-code-swap'
/** The node's data, which is also the `node.data` the view receives. */
export interface SwapNoticeData {
  readonly title: string
  readonly body: string
}

/** The fields of DSH's SessionEventLike this Definition reads. */
interface EventLike {
  readonly type: string
  readonly seq: number
  readonly surfaceOp?: unknown
  readonly data: { readonly id?: unknown, readonly source?: { readonly kind?: unknown, readonly summary?: unknown } }
}

interface ContextLike {
  readonly key: string
  readonly id: string
  readonly start?: { readonly event: EventLike, readonly location: unknown }
}

interface MatchResult {
  readonly id: string
  readonly role: 'start' | 'update'
  readonly exclusive: true
}

export const swapDefinition = {
  kind: SWAP_NODE_KIND,
  target: 'chat',
  match(event: EventLike): MatchResult | null {
    if (event.type !== 'user/message' || event.data.source?.kind !== SWAP_SOURCE_KIND) return null
    if (typeof event.surfaceOp !== 'object' || event.surfaceOp === null) return null
    const id = String(event.data.id)
    const cut = id.lastIndexOf(':')
    // `<swap id>:<n>`: the first placeholder of a swap starts the node, a second one joins it.
    return { id: cut < 0 ? id : id.slice(0, cut), role: cut < 0 || id.slice(cut + 1) === '0' ? 'start' : 'update', exclusive: true }
  },
  start(): null {
    return null
  },
  update(): null {
    return null
  },
  buildViewNode(context: ContextLike): unknown {
    if (context.start === undefined) return null
    const raw = context.start.event.data.source?.summary
    const summary = typeof raw === 'string' ? raw : ''
    const cut = summary.indexOf('\n')
    const data: SwapNoticeData = cut < 0 ? { title: summary, body: '' } : { title: summary.slice(0, cut), body: summary.slice(cut + 1) }
    return {
      key: context.key,
      id: context.id,
      kind: SWAP_NODE_KIND,
      target: 'chat',
      anchorSeq: context.start.event.seq,
      location: context.start.location,
      // The turn level stays visible when DSH folds a finished turn's process.
      groupTree: 'turn',
      visibility: 'visible',
      data,
    }
  },
}
