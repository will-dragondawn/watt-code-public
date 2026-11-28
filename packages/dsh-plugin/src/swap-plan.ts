/**
 * Swap-out planning: which whole cycles leave the model's context at this step.
 * A pure function of the ledger, the current surface and the settings.
 *
 * The cycle holding the current human message is protected. The cycles before
 * it form the front segment, the ones after it the back segment; each segment
 * is swapped oldest-first into at most one placeholder, the front one first.
 */

import type { Cycle, Ledger, SessionEventLike } from './swap-ledger.js'
import { isPlaceholder, recordOf, releasable, userSourceKind } from './swap-ledger.js'
import type { UserMessageLike } from './runtime-notice.js'

export interface SwapSettings {
  readonly v: 2
  readonly highPercent: number
  readonly lowPercent: number
  /** Newest not-yet-swapped cycles that stay, counting the newest one as the first. */
  readonly keepCycles: number
}

export const DEFAULT_SWAP_SETTINGS: SwapSettings = { v: 2, highPercent: 60, lowPercent: 20, keepCycles: 5 }

const SETTING_KEYS = ['highPercent', 'keepCycles', 'lowPercent', 'v']

function percent(value: unknown, name: string): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0.1 || value > 99.9) {
    throw new Error(`${name} must be a number from 0.1 to 99.9`)
  }
  return value
}

/** Validate stored or submitted settings; an unknown version, an extra field or an out-of-range value throws. */
export function parseSwapSettings(value: unknown): SwapSettings {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) throw new Error('swap settings must be an object')
  const record = value as Record<string, unknown>
  if (record.v !== 2) throw new Error('swap settings have an unsupported version')
  if (JSON.stringify(Object.keys(record).sort()) !== JSON.stringify(SETTING_KEYS)) {
    throw new Error('swap settings must have exactly v, highPercent, lowPercent and keepCycles')
  }
  const highPercent = percent(record.highPercent, 'highPercent')
  const lowPercent = percent(record.lowPercent, 'lowPercent')
  if (lowPercent >= highPercent) throw new Error('lowPercent must be below highPercent')
  const keepCycles = record.keepCycles
  if (typeof keepCycles !== 'number' || !Number.isInteger(keepCycles) || keepCycles < 1 || keepCycles > 1000) {
    throw new Error('keepCycles must be an integer from 1 to 1000')
  }
  return { v: 2, highPercent, lowPercent, keepCycles }
}

export interface SwapRange {
  /** First replaced surface node (may be an earlier placeholder). */
  readonly startSeq: number
  readonly endSeq: number
  readonly shadowedSeqs: readonly number[]
  /** The cycles the block covers once merged; written into the placeholder. */
  readonly firstCycle: number
  readonly lastCycle: number
  /** Releasable tokens of the cycles newly swapped by this range. */
  readonly tokens: number
}

export type SwapDecision =
  | { readonly kind: 'none' }
  | { readonly kind: 'swap', readonly ranges: readonly SwapRange[] }
  | { readonly kind: 'stuck' }

/** The cycle holding the current human message: the open one when a human message is entering. */
export function protectedCycle(ledger: Ledger, events: readonly SessionEventLike[], entering: readonly UserMessageLike[]): number {
  const open = ledger.cycles.length - 1
  if (entering.some(message => message.source.kind === 'user')) return open
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index]
    if (event === undefined || userSourceKind(event) !== 'user') continue
    const cycle = ledger.cycles.find(candidate => candidate.seqs.includes(event.seq))
    if (cycle !== undefined) return cycle.index
  }
  return open
}

type Unit =
  | { readonly kind: 'placeholder', readonly seq: number, readonly first: number, readonly last: number }
  | { readonly kind: 'cycle', readonly cycle: Cycle, readonly nodes: readonly number[] }
  | { readonly kind: 'stop' }

/**
 * The surface as an ordered list of units: placeholders (with the cycles they
 * cover), whole cycles, and `stop` for anything a range may not cross.
 */
function unitsOf(ledger: Ledger, surface: readonly number[], events: readonly SessionEventLike[]): Unit[] {
  const eventOf = new Map(events.map(event => [event.seq, event]))
  const cycleOf = new Map<number, Cycle>()
  for (const cycle of ledger.cycles) for (const seq of cycle.seqs) cycleOf.set(seq, cycle)
  // Runs of swapped cycles pair with the placeholders in surface order.
  const runs: { first: number, last: number }[] = []
  for (const cycle of ledger.cycles) {
    if (!cycle.swapped) continue
    const run = runs.at(-1)
    if (run !== undefined && run.last === cycle.index - 1) run.last = cycle.index
    else runs.push({ first: cycle.index, last: cycle.index })
  }
  const units: Unit[] = []
  let placeholders = 0
  for (const seq of surface) {
    const event = eventOf.get(seq)
    const cycle = cycleOf.get(seq)
    const previous = units.at(-1)
    if (event !== undefined && isPlaceholder(event)) {
      const run = runs[placeholders]
      placeholders += 1
      units.push(run === undefined ? { kind: 'stop' } : { kind: 'placeholder', seq, first: run.first, last: run.last })
    } else if (cycle === undefined) {
      units.push({ kind: 'stop' })
    } else if (previous?.kind === 'cycle' && previous.cycle === cycle) {
      (previous.nodes as number[]).push(seq)
    } else {
      units.push({ kind: 'cycle', cycle, nodes: [seq] })
    }
  }
  return units
}

interface Picked {
  readonly range: SwapRange | undefined
  /** A placeholder this segment had to cover was left uncovered. */
  readonly blocked: boolean
}

/**
 * Take units oldest-first until `need` is met and every placeholder that must
 * be covered is; stop at anything that may not be crossed.
 */
function pick(units: readonly Unit[], allowed: ReadonlySet<number>, need: number, mustCover: ReadonlySet<number>): Picked {
  const taken: Unit[] = []
  let tokens = 0
  let lastCycleAt = -1
  const uncovered = new Set(mustCover)
  for (const unit of units) {
    if (unit.kind === 'stop') break
    if (unit.kind === 'cycle') {
      if (!allowed.has(unit.cycle.index) || unit.cycle.holdsFixedNode || unit.nodes.length !== unit.cycle.seqs.length) break
      if (tokens >= need && uncovered.size === 0) break
      tokens += releasable(unit.cycle)
      lastCycleAt = taken.length
    } else {
      // A placeholder is only worth replacing together with a cycle next to it.
      if (tokens >= need && uncovered.size === 0) break
      uncovered.delete(unit.seq)
    }
    taken.push(unit)
  }
  if (lastCycleAt < 0) return { range: undefined, blocked: uncovered.size > 0 }
  // Drop a trailing placeholder that was not required: it stays as it is.
  let end = taken.length - 1
  while (end > lastCycleAt) {
    const unit = taken[end]
    if (unit?.kind === 'placeholder' && mustCover.has(unit.seq)) break
    end -= 1
  }
  const chosen = taken.slice(0, end + 1)
  const shadowedSeqs = chosen.flatMap(unit => unit.kind === 'placeholder' ? [unit.seq] : unit.kind === 'cycle' ? unit.nodes : [])
  const indexes = chosen.flatMap(unit => unit.kind === 'placeholder' ? [unit.first, unit.last] : unit.kind === 'cycle' ? [unit.cycle.index] : [])
  const startSeq = shadowedSeqs[0]
  const endSeq = shadowedSeqs.at(-1)
  if (startSeq === undefined || endSeq === undefined) return { range: undefined, blocked: uncovered.size > 0 }
  return {
    range: { startSeq, endSeq, shadowedSeqs, firstCycle: Math.min(...indexes), lastCycle: Math.max(...indexes), tokens },
    blocked: [...mustCover].some(seq => !shadowedSeqs.includes(seq)),
  }
}

export function planSwap(input: {
  readonly ledger: Ledger
  /** Seqs of the nodes the model currently sees, in order. */
  readonly surface: readonly number[]
  readonly events: readonly SessionEventLike[]
  /** The messages about to enter this step. */
  readonly entering: readonly UserMessageLike[]
  readonly settings: SwapSettings
}): SwapDecision {
  const { ledger, surface, events, entering, settings } = input
  const { lastInput, lastInputSeq, lastSwapSeq, contextWindow } = ledger
  if (lastInput === null || lastInputSeq === null || contextWindow === null) return { kind: 'none' }
  if (lastSwapSeq !== null && lastSwapSeq > lastInputSeq) return { kind: 'none' }
  if (lastInput < settings.highPercent / 100 * contextWindow) return { kind: 'none' }

  const guarded = protectedCycle(ledger, events, entering)
  const open = ledger.cycles.length - 1
  // The newest keepCycles cycles not yet swapped stay; the open one is the first of them.
  const kept = new Set(ledger.cycles.filter(cycle => !cycle.swapped).slice(-settings.keepCycles).map(cycle => cycle.index))
  const front = new Set(ledger.cycles.filter(cycle => !cycle.swapped && cycle.index < guarded).map(cycle => cycle.index))
  const back = new Set(ledger.cycles
    .filter(cycle => !cycle.swapped && cycle.index > guarded && cycle.index !== open && !kept.has(cycle.index))
    .map(cycle => cycle.index))

  const units = unitsOf(ledger, surface, events)
  // A fixed message between the protected cycle's members splits it into several
  // units: the front ends before its first one, the back starts after its last.
  const isGuarded = (unit: Unit): boolean => unit.kind === 'cycle' && unit.cycle.index === guarded
  const guardedAt = units.findIndex(isGuarded)
  const guardedEnd = units.reduce((last, unit, index) => isGuarded(unit) ? index : last, -1)
  const before = guardedAt < 0 ? units : units.slice(0, guardedAt)
  const after = guardedAt < 0 ? [] : units.slice(guardedEnd + 1)
  // The head of the log (the system prompt) precedes the first unit a range may start at.
  const start = before.findIndex(unit => unit.kind !== 'stop')
  const frontUnits = start < 0 ? [] : before.slice(start)
  // A placeholder before the protected cycle that is not at the very front is
  // the previous human message's back block: the front range must absorb it.
  const stale = new Set(frontUnits.flatMap((unit, index) => unit.kind === 'placeholder' && index > 0 ? [unit.seq] : []))

  const need = lastInput - settings.lowPercent / 100 * contextWindow
  const first = pick(frontUnits, front, need, stale)
  const ranges: SwapRange[] = first.range === undefined ? [] : [first.range]
  const remaining = need - (first.range?.tokens ?? 0)
  if (remaining > 0 && !first.blocked) {
    const second = pick(after, back, remaining, new Set())
    if (second.range !== undefined) ranges.push(second.range)
  }
  return ranges.length === 0 ? { kind: 'stuck' } : { kind: 'swap', ranges }
}

/** The tool-call ids an assistant event requested. */
export function toolCallIds(event: SessionEventLike): string[] {
  if (event.type !== 'assistant/message') return []
  const content = recordOf(recordOf(event.data).message).content
  if (!Array.isArray(content)) return []
  return content.flatMap((block) => {
    const record = recordOf(block)
    return record.type === 'tool-call' && typeof record.id === 'string' ? [record.id] : []
  })
}

/** The tool-call id a tool/result event answers. */
export function toolResultId(event: SessionEventLike): string | undefined {
  if (event.type !== 'tool/result') return undefined
  const id = recordOf(recordOf(event.data).message).toolCallId
  return typeof id === 'string' ? id : undefined
}
