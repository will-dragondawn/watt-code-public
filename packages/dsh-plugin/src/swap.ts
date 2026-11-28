/**
 * Swap-out at the host: before a step's request, replace the oldest whole
 * cycles with fixed-template placeholders when the last real input reached the
 * high watermark. Each replacement is a `compaction/prune` event directly
 * followed by a `user/message` carrying a surface `replace`, so the rewrite is
 * recorded in the session log and the original events stay untouched.
 */

import type { Ledger, SessionEventLike } from './swap-ledger.js'
import { foldLedger, isPlaceholder } from './swap-ledger.js'
import type { SwapRange, SwapSettings } from './swap-plan.js'
import { planSwap, protectedCycle, toolCallIds, toolResultId } from './swap-plan.js'
import type { UserMessageLike } from './runtime-notice.js'

export const SWAP_SOURCE_KIND = 'watt-code-swap'
export const SWAP_STUCK_MESSAGE = 'Context unhealthy: the most recent content exceeds the high watermark and nothing can be swapped out; this turn ends.'

function pad(value: number): string {
  return String(value).padStart(6, '0')
}

/** Fixed length: the three numbers are zero-padded to 6 digits. */
export function placeholderText(firstCycle: number, lastCycle: number): string {
  return `[context swapped out: cycles ${pad(firstCycle)}-${pad(lastCycle)} (${pad(lastCycle - firstCycle + 1)} cycles) are no longer in your context; the original messages are kept in the session log]`
}

function count(value: number): string {
  return Math.round(value).toLocaleString('en-US')
}

/**
 * The human-facing account of one swap, kept in the placeholders'
 * `source.summary` (never model-visible): a first line saying what triggered
 * it and which cycles left, then a line with how much. The conversation notice
 * shows exactly this.
 */
export function swapSummary(input: number, highTokens: number, cycles: readonly number[], tokens: number): string {
  const runs: string[] = []
  const sorted = [...cycles].sort((left, right) => left - right)
  for (let index = 0; index < sorted.length; index += 1) {
    const first = sorted[index]
    let last = first
    while (sorted[index + 1] === (last ?? 0) + 1) {
      index += 1
      last = sorted[index]
    }
    runs.push(first === last ? `cycle ${String(first)}` : `cycle ${String(first)}–${String(last)}`)
  }
  const moved = runs.length <= 1 ? runs.join('') : `${runs.slice(0, -1).join(', ')} and ${runs.at(-1) ?? ''}`
  const cycleCount = sorted.length === 1 ? '1 cycle' : `${String(sorted.length)} cycles`
  return `Input ${count(input)} tokens reached the high watermark ${count(highTokens)}; swapped out ${moved}\n`
    + `This swap moved ${cycleCount}, ${count(tokens)} tokens in total. The original content is still saved in full in the session log; the conversation shown here is not affected.`
}

export class SwapStuckError extends Error {
  constructor() {
    super(SWAP_STUCK_MESSAGE)
    this.name = 'SwapStuckError'
  }
}

/** The one check before writing; any violation is an internal error and nothing is written. */
export function checkRanges(
  ranges: readonly SwapRange[],
  ledger: Ledger,
  surface: readonly number[],
  events: readonly SessionEventLike[],
  entering: readonly UserMessageLike[],
): void {
  const fail = (reason: string): never => {
    throw new Error(`watt-code swap: refused range (${reason})`)
  }
  const eventOf = new Map(events.map(event => [event.seq, event]))
  const guarded = new Set(ledger.cycles[protectedCycle(ledger, events, entering)]?.seqs)
  const open = new Set(ledger.cycles.at(-1)?.seqs)
  const shadowed = new Set<number>()
  for (const range of ranges) {
    const start = surface.indexOf(range.startSeq)
    const end = surface.indexOf(range.endSeq)
    if (start < 0 || end < start) fail('not a surface span')
    const nodes = surface.slice(start, end + 1)
    if (JSON.stringify(nodes) !== JSON.stringify(range.shadowedSeqs)) fail('shadowedSeqs do not match the span')
    for (const seq of nodes) {
      const type = eventOf.get(seq)?.type
      if (type === 'system/message' || type === 'developer/message') fail(`covers a ${type}`)
      if (guarded.has(seq)) fail('covers the current human message\'s cycle')
      if (open.has(seq)) fail('covers the newest cycle')
      if (shadowed.has(seq)) fail('ranges overlap')
      shadowed.add(seq)
    }
  }
  // A tool call and its result leave together or stay together. Providers may
  // reuse a call id in a later step, so a result pairs with the nearest earlier
  // call of its id, in surface order.
  const callAt = new Map<string, number>()
  for (const seq of surface) {
    const event = eventOf.get(seq)
    if (event === undefined) continue
    for (const id of toolCallIds(event)) callAt.set(id, seq)
    const id = toolResultId(event)
    if (id === undefined) continue
    const call = callAt.get(id)
    callAt.delete(id)
    if (call !== undefined && shadowed.has(call) !== shadowed.has(seq)) fail('splits a tool call from its result')
  }
  const remaining = surface.filter((seq) => {
    const event = eventOf.get(seq)
    return !shadowed.has(seq) && event !== undefined && isPlaceholder(event)
  }).length
  if (remaining + ranges.length > 2) fail('would leave more than two placeholders')
}

type AppendInput =
  | readonly [type: 'compaction/prune', data: { shadowedRange: { start: number, end: number }, shadowedSeqs: number[], shadowedTokenCount: number }]
  | readonly [type: 'user/message', data: UserMessageLike, opts: { surfaceOp: { op: 'replace', startSeq: number, endSeq: number }, sourceEventSeqs: number[] }]

export interface SessionLike {
  snapshotEvents(): readonly SessionEventLike[]
  readonly surface: { readonly nodes: readonly number[] }
  append(inputs: AppendInput[]): unknown
}

/**
 * Called in the agent/pre-step listener, before next(). `contextWindow` is the
 * window of the model selected for this step (null when unknown): after a model
 * switch the log still holds the previous model's window.
 */
export function swapBeforeStep(
  session: SessionLike,
  entering: readonly UserMessageLike[],
  settings: SwapSettings,
  contextWindow: number | null,
): void {
  const events = session.snapshotEvents()
  const surface = [...session.surface.nodes]
  const ledger = { ...foldLedger(events), contextWindow }
  const decision = planSwap({ ledger, surface, events, entering, settings })
  if (decision.kind === 'none') return
  if (decision.kind === 'stuck') throw new SwapStuckError()
  checkRanges(decision.ranges, ledger, surface, events, entering)
  // One id prefix per swap: the conversation node groups a swap's placeholders by it.
  // A swap needs a usage newer than the last swap, so that usage's seq names it.
  const batch = `watt-code-swap-${String(ledger.lastInputSeq)}`
  const shadowed = new Set(decision.ranges.flatMap(range => range.shadowedSeqs))
  const moved = ledger.cycles.filter(cycle => !cycle.swapped && cycle.seqs.some(seq => shadowed.has(seq))).map(cycle => cycle.index)
  const summary = swapSummary(
    ledger.lastInput ?? 0,
    settings.highPercent / 100 * (ledger.contextWindow ?? 0),
    moved,
    decision.ranges.reduce((sum, range) => sum + range.tokens, 0),
  )
  session.append(decision.ranges.flatMap((range, index): AppendInput[] => {
    const text = placeholderText(range.firstCycle, range.lastCycle)
    const shadowedSeqs = [...range.shadowedSeqs]
    return [
      ['compaction/prune', { shadowedRange: { start: range.startSeq, end: range.endSeq }, shadowedSeqs, shadowedTokenCount: range.tokens }],
      ['user/message', {
        id: `${batch}:${index}`,
        role: 'user',
        content: [{ type: 'text', text }],
        source: { kind: SWAP_SOURCE_KIND, form: 'notice', summary },
      }, { surfaceOp: { op: 'replace', startSeq: range.startSeq, endSeq: range.endSeq }, sourceEventSeqs: shadowedSeqs }],
    ]
  }))
}
