/**
 * The turn-level conversation node for a complete/give_up conclusion.
 *
 * DSH folds every tool call into a finished turn's process, so the conclusion
 * would be hidden. This Definition exclusively claims a valid conclusion call
 * (and its successful result, recognized by the presentation meta the host
 * writes) on the chat target, so the generic tool row is never built, and
 * places one node at the `turn` group-tree position, which whole-turn folding
 * leaves visible.
 *
 * Pure data: no React, DOM or host dependency, so it runs directly under Node.
 * `match` is stateless: when history is paged, a newer result can be seen
 * before its older call, so nothing may depend on having seen the call.
 * Streaming chunks are not claimed: the assistant and turn-process Definitions
 * on the same target need them.
 */

import { FINAL_META_KEY, visibleFinalMessage, type FinalMessage } from './final-message.js'

export const FINAL_NODE_KIND = 'watt-code-final'

/** The node's data, which is also the `node.data` the view receives. */
export interface FinalNodeData {
  /** From the call's arguments: only valid calls are claimed, so it is always present. */
  readonly message: FinalMessage
  /** The claimed result arrived, or the call's step has ended. */
  readonly settled: boolean
}

interface FinalState {
  readonly message: FinalMessage
  readonly result: boolean
}

/** The fields of DSH's SessionEventLike this Definition reads. */
interface EventLike {
  readonly type: string
  readonly seq: number
  readonly surfaceOp?: string
  readonly data: {
    readonly callId?: unknown
    readonly name?: unknown
    readonly arguments?: unknown
    readonly meta?: unknown
    readonly message?: { readonly source?: { readonly callId?: unknown } }
  }
}

interface MatchLike {
  readonly event: EventLike
}

/** The fields of DSH's ConversationLocation this Definition reads. */
type LocationLike =
  | { readonly kind: 'step', readonly step: { readonly status: string } }
  | { readonly kind: string }

/** The fields of DSH's ConversationNodeContext this Definition reads. */
interface ContextLike {
  readonly key: string
  readonly id: string
  readonly state: FinalState | undefined
  readonly start?: { readonly event: EventLike, readonly location: LocationLike }
}

interface MatchResult {
  readonly id: string
  readonly role: 'start' | 'update'
  readonly exclusive: true
}

function callMessage(event: EventLike): FinalMessage | undefined {
  const { name, arguments: argsRaw } = event.data
  if (typeof name !== 'string' || typeof argsRaw !== 'string') return undefined
  return visibleFinalMessage({ name, argsRaw })
}

function isFinalResult(event: EventLike): boolean {
  const meta = event.data.meta
  if (typeof meta !== 'object' || meta === null || Array.isArray(meta)) return false
  const outcome = (meta as Record<string, unknown>)[FINAL_META_KEY]
  return outcome === 'complete' || outcome === 'give_up'
}

function stepClosed(location: LocationLike | undefined): boolean {
  return location !== undefined && location.kind === 'step'
    && (location as { readonly step: { readonly status: string } }).step.status === 'closed'
}

export const finalDefinition = {
  kind: FINAL_NODE_KIND,
  target: 'chat',
  match(event: EventLike): MatchResult | null {
    if (event.type === 'tool/call' && callMessage(event) !== undefined) {
      return { id: String(event.data.callId), role: 'start', exclusive: true }
    }
    if (event.type === 'tool/result' && event.surfaceOp === 'append' && isFinalResult(event)) {
      return { id: String(event.data.message?.source?.callId), role: 'update', exclusive: true }
    }
    return null
  },
  start(_context: ContextLike, match: MatchLike): FinalState {
    const message = callMessage(match.event)
    if (message === undefined) throw new Error('watt-code-final start requires a valid conclusion call')
    return { message, result: false }
  },
  update(context: ContextLike & { readonly state: FinalState }, match: MatchLike): FinalState {
    return match.event.type === 'tool/result' ? { ...context.state, result: true } : context.state
  },
  buildViewNode(context: ContextLike): unknown {
    // Only the result is loaded so far (its call is on an older page): DSH
    // replays this Context once the call arrives.
    if (context.state === undefined || context.start === undefined) return null
    const data: FinalNodeData = {
      message: context.state.message,
      settled: context.state.result || stepClosed(context.start.location),
    }
    return {
      key: context.key,
      id: context.id,
      kind: FINAL_NODE_KIND,
      target: 'chat',
      anchorSeq: context.start.event.seq,
      location: context.start.location,
      groupTree: 'turn',
      visibility: 'visible',
      data,
    }
  },
}
