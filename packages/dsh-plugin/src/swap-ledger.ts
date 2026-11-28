/**
 * The swap-out ledger: cycles and their measured token costs, folded from the
 * session log alone. Nothing here is stored; the same log always folds to the
 * same ledger, so a restart or a fork needs no reconciliation.
 *
 * A cycle starts at an assistant message that carries usage and runs up to the
 * next one. Its cost is the difference between the two requests' real input,
 * plus what this plugin swapped out in between. A cost that cannot be measured
 * that way is recorded as 0 and marked, never estimated.
 */

import { BASE_PROBE_EVENT } from './swap-base-probe.js'
import { SWAP_SOURCE_KIND } from './swap.js'

export interface TokenUsageLike {
  readonly inputTokens: number
  readonly outputTokens?: number
  readonly cacheReadTokens?: number
  readonly cacheWriteTokens?: number
}

export type SurfaceOpLike = 'append' | { readonly op: 'replace', readonly startSeq: number, readonly endSeq: number }

/** The fields of a DSH session event the swap modules read. */
export interface SessionEventLike {
  readonly type: string
  readonly seq: number
  readonly data: unknown
  readonly surfaceOp?: SurfaceOpLike
}

export type CycleState = 'measured' | 'unknown' | 'anomaly' | 'open'

export interface Cycle {
  /** Position in the log, from 0. */
  readonly index: number
  /** Seqs of its message events, in log order. */
  readonly seqs: readonly number[]
  readonly tokens: number
  readonly state: CycleState
  /** Its events are covered by a replacement. */
  readonly swapped: boolean
  /** A system/message or developer/message sits between its first and last member. */
  readonly holdsFixedNode: boolean
}

export interface Ledger {
  readonly cycles: readonly Cycle[]
  /** Input of the latest boundary event. */
  readonly lastInput: number | null
  readonly lastInputSeq: number | null
  /** Seq of this plugin's latest compaction/prune. */
  readonly lastSwapSeq: number | null
  /** Input of a successful base probe; null without one. */
  readonly baseInput: number | null
  /** From the latest request/context. */
  readonly contextWindow: number | null
}

/** inputTokens + cacheReadTokens + cacheWriteTokens, a missing part counting as 0. */
export function totalInput(usage: { inputTokens: number, cacheReadTokens?: number, cacheWriteTokens?: number }): number {
  return usage.inputTokens + (usage.cacheReadTokens ?? 0) + (usage.cacheWriteTokens ?? 0)
}

export function recordOf(value: unknown): Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Record<string, unknown> : {}
}

/** `source.kind` of a user/message event, or undefined for any other event. */
export function userSourceKind(event: SessionEventLike): string | undefined {
  if (event.type !== 'user/message') return undefined
  const kind = recordOf(recordOf(event.data).source).kind
  return typeof kind === 'string' ? kind : undefined
}

export function isPlaceholder(event: SessionEventLike): boolean {
  return userSourceKind(event) === SWAP_SOURCE_KIND
}

function usageOf(event: SessionEventLike): TokenUsageLike | undefined {
  if (event.type !== 'assistant/message') return undefined
  const usage = recordOf(event.data).usage
  if (usage === undefined) return undefined
  const input = recordOf(usage).inputTokens
  return typeof input === 'number' ? usage as TokenUsageLike : undefined
}

function isMember(event: SessionEventLike): boolean {
  if (event.surfaceOp !== 'append') return false
  if (event.type === 'assistant/message' || event.type === 'tool/result') return true
  return event.type === 'user/message' && !isPlaceholder(event)
}

interface BaseRecord {
  readonly input: number | null
}

function baseRecordOf(event: SessionEventLike): BaseRecord {
  const data = recordOf(event.data)
  return { input: data.v === 1 && data.status === 'ok' && typeof data.input === 'number' ? data.input : null }
}

interface Building {
  seqs: number[]
  tokens: number
  state: CycleState
}

/** Fold the whole session log into the ledger. */
export function foldLedger(events: readonly SessionEventLike[]): Ledger {
  const cycles: Building[] = [{ seqs: [], tokens: 0, state: 'open' }]
  const cycleOfSeq = new Map<number, number>()
  const typeOfSeq = new Map<number, string>()
  let surface: number[] = []

  let lastInput: number | null = null
  let lastInputSeq: number | null = null
  let lastSwapSeq: number | null = null
  let contextWindow: number | null = null
  let base: BaseRecord | undefined
  // The first boundary's input and whether the header changed before it: cycle 0
  // is settled from these once the base probe record is known.
  let firstInput: number | null = null
  let firstComparable = true

  // Since the latest boundary.
  let removed = 0
  let headerChanged = false
  let coveredUnmeasured = false

  let lastHeader: string | null = null
  let systemSeen = false
  let prune: { seq: number, tokens: number } | undefined

  const cycleZero = (record: BaseRecord | undefined): { tokens: number, state: CycleState } => {
    if (firstInput === null) return { tokens: 0, state: 'open' }
    if (record === undefined || record.input === null || !firstComparable) return { tokens: 0, state: 'unknown' }
    const delta = firstInput - record.input
    return delta >= 0 ? { tokens: delta, state: 'measured' } : { tokens: 0, state: 'anomaly' }
  }
  const stateNow = (index: number): CycleState => index === 0 ? cycleZero(base).state : cycles[index]?.state ?? 'open'

  for (const event of events) {
    const pending = prune
    prune = undefined
    typeOfSeq.set(event.seq, event.type)
    const data = recordOf(event.data)

    if (event.type === 'request/header') {
      const header = JSON.stringify(data.header)
      if (lastHeader !== null && header !== lastHeader) headerChanged = true
      lastHeader = header
    } else if (event.type === 'request/context') {
      contextWindow = typeof data.contextWindow === 'number' ? data.contextWindow : null
    } else if (event.type === BASE_PROBE_EVENT) {
      base ??= baseRecordOf(event)
    } else if (event.type === 'compaction/prune') {
      prune = { seq: event.seq, tokens: typeof data.shadowedTokenCount === 'number' ? data.shadowedTokenCount : 0 }
    } else if (event.type === 'system/message') {
      if (systemSeen) headerChanged = true
      systemSeen = true
    }

    const op = event.surfaceOp
    if (op === undefined) continue
    if (op !== 'append') {
      const start = surface.indexOf(op.startSeq)
      const end = surface.indexOf(op.endSeq)
      if (start < 0 || end < start) continue
      const shadowed = surface.slice(start, end + 1)
      surface = [...surface.slice(0, start), event.seq, ...surface.slice(end + 1)]
      if (pending !== undefined && pending.seq === event.seq - 1 && isPlaceholder(event)) {
        // One of this plugin's swaps: the prune directly before prices it.
        removed += pending.tokens
        lastSwapSeq = pending.seq
        const covered = new Set(shadowed.flatMap(seq => cycleOfSeq.get(seq) ?? []))
        for (const index of covered) if (stateNow(index) !== 'measured') coveredUnmeasured = true
      }
      continue
    }
    surface.push(event.seq)
    if (!isMember(event)) continue

    const usage = usageOf(event)
    if (usage !== undefined) {
      const input = totalInput(usage)
      const closing = cycles.at(-1)
      if (closing !== undefined && cycles.length === 1) {
        firstInput = input
        firstComparable = !headerChanged
      } else if (closing !== undefined && lastInput !== null) {
        const delta = input - lastInput + removed
        if (headerChanged || coveredUnmeasured) closing.state = 'unknown'
        else if (delta >= 0) { closing.state = 'measured'; closing.tokens = delta }
        else closing.state = 'anomaly'
      }
      lastInput = input
      lastInputSeq = event.seq
      removed = 0
      headerChanged = false
      coveredUnmeasured = false
      cycles.push({ seqs: [], tokens: 0, state: 'open' })
    }
    cycles.at(-1)?.seqs.push(event.seq)
    cycleOfSeq.set(event.seq, cycles.length - 1)
  }

  const zero = cycles[0]
  if (zero !== undefined && cycles.length > 1) Object.assign(zero, cycleZero(base))

  const position = new Map(surface.map((seq, index) => [seq, index]))
  return {
    cycles: cycles.map((cycle, index): Cycle => {
      const positions = cycle.seqs.flatMap(seq => position.get(seq) ?? [])
      const first = Math.min(...positions)
      const last = Math.max(...positions)
      const fixed = positions.length > 0 && surface.slice(first, last + 1).some((seq) => {
        const type = typeOfSeq.get(seq)
        return type === 'system/message' || type === 'developer/message'
      })
      return {
        index,
        seqs: cycle.seqs,
        tokens: cycle.tokens,
        state: cycle.state,
        swapped: cycle.seqs.length > 0 && positions.length === 0,
        holdsFixedNode: fixed,
      }
    }),
    lastInput,
    lastInputSeq,
    lastSwapSeq,
    baseInput: base?.input ?? null,
    contextWindow,
  }
}

/** What swapping a cycle out frees in the plan: its tokens when measured, else 0. */
export function releasable(cycle: Cycle): number {
  return cycle.state === 'measured' ? cycle.tokens : 0
}
