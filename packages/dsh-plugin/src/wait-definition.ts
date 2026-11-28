/** Project a settled wait's original reason without claiming its tool row. */
export const WAIT_NODE_KIND = 'watt-code-wait'

interface EventLike {
  readonly type: string
  readonly seq: number
  readonly surfaceOp?: string
  readonly data: {
    readonly name?: unknown
    readonly arguments?: unknown
    readonly callId?: unknown
    readonly error?: { readonly name?: string, readonly code?: string }
    readonly message?: { readonly source?: { readonly callId?: unknown } }
  }
}

interface ContextLike {
  readonly key: string
  readonly id: string
  readonly start?: { readonly event: EventLike, readonly location: unknown }
  readonly state?: { readonly reason: string, readonly show: boolean }
}

function reasonOf(event: EventLike): string | undefined {
  if (event.data.name !== 'wait' || typeof event.data.arguments !== 'string') return undefined
  try {
    const args: unknown = JSON.parse(event.data.arguments)
    if (typeof args !== 'object' || args === null || Array.isArray(args) || Object.keys(args).length !== 1) return undefined
    const { waiting_for: reason } = args as { waiting_for?: unknown }
    return typeof reason === 'string' ? reason : undefined
  } catch {
    return undefined
  }
}

export const waitDefinition = {
  kind: WAIT_NODE_KIND,
  target: 'chat',
  match(event: EventLike): { id: string, role: 'start' | 'update' } | null {
    if (event.type === 'tool/call' && typeof event.data.callId === 'string' && reasonOf(event) !== undefined) {
      return { id: event.data.callId, role: 'start' }
    }
    // Results can arrive before calls during history paging. The assembler joins
    // them by call ID; only a valid wait start can produce a node.
    const resultId = event.data.message?.source?.callId
    return event.type === 'tool/result' && event.surfaceOp === 'append' && typeof resultId === 'string'
      ? { id: resultId, role: 'update' }
      : null
  },
  start(_context: ContextLike, match: { event: EventLike }): NonNullable<ContextLike['state']> {
    const reason = reasonOf(match.event)
    if (reason === undefined) throw new Error('wait node requires a valid wait call')
    return { reason, show: false }
  },
  update(context: ContextLike & { state: NonNullable<ContextLike['state']> }, match: { event: EventLike }): NonNullable<ContextLike['state']> {
    const error = match.event.data.error
    return { ...context.state, show: error?.name !== 'AutoReviewDeniedError' && error?.code !== 'AUTO_REVIEW_DENIED' }
  },
  buildViewNode(context: ContextLike): unknown {
    if (context.start === undefined || context.state?.show !== true) return null
    return {
      key: context.key, id: context.id, kind: WAIT_NODE_KIND, target: 'chat',
      anchorSeq: context.start.event.seq, location: context.start.location,
      groupTree: 'turn', visibility: 'visible', data: { reason: context.state.reason },
    }
  },
}
