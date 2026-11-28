/**
 * The order of a session's system prompt sections: its applied slots and the
 * included sections of its copy of service instructions, as one sequence.
 * Pure and browser-safe. Nothing is cached: every step composes it again.
 */

import type { RegistrationId } from './runtime-protocol.js'
import type { RecordedSlot } from './prompt-slots-protocol.js'
import { ORDER_MAX, ORDER_MIN, SLOTS_MAX_BYTES, isOrder, slotSource } from './prompt-slots-protocol.js'
import type { SessionServiceCopy } from './service-sections-protocol.js'

export type SequencePart =
  | { from: 'slot', index: number, source: string, content: string, order: number }
  | { from: 'service', registrationId: RegistrationId, name: string, sectionId: string, source: string, content: string, order: number }

export type SequenceProblem =
  | { kind: 'missing-order', where: string }
  | { kind: 'bad-order', where: string, order: unknown }
  | { kind: 'duplicate-order', order: number, first: string, second: string }
  | { kind: 'too-large', total: number, max: number }

/** A recorded slot with its content resolved: from the apply (in memory) or, after a restore, from the sent prompt. */
export interface ResolvedSlot { recorded: RecordedSlot, content: string }

const encoder = new TextEncoder()

/** How a slot is named in a problem: its 1-based position in the list as submitted. */
export function slotWhere(index: number): string {
  return `section ${String(index + 1)}`
}

/** A service section's separator-line source, also its name in a problem. */
export function sectionSource(name: string, sectionId: string): string {
  return `service ${name}/${sectionId}`
}

/**
 * Check a session's whole sequence (R1, R12): applied slots plus every included section of the copy,
 * open or not. Returns the first problem, or null.
 */
export function checkSequence(slots: readonly RecordedSlot[], services: readonly SessionServiceCopy[]): SequenceProblem | null {
  const entries: Array<{ where: string, order: unknown, bytes: number }> = [
    ...slots.map((slot, index) => ({ where: slotWhere(index), order: slot.order as unknown, bytes: slot.kind === 'text' ? encoder.encode(slot.text).length : slot.bytes })),
    ...services.flatMap(service => service.sections.filter(section => section.include).map(section => ({
      where: sectionSource(service.name, section.id), order: section.order as unknown, bytes: encoder.encode(section.text).length,
    }))),
  ]
  const seen = new Map<number, string>()
  for (const entry of entries) {
    if (entry.order === undefined || entry.order === null) return { kind: 'missing-order', where: entry.where }
    if (!isOrder(entry.order)) return { kind: 'bad-order', where: entry.where, order: entry.order }
    const first = seen.get(entry.order)
    if (first !== undefined) return { kind: 'duplicate-order', order: entry.order, first, second: entry.where }
    seen.set(entry.order, entry.where)
  }
  const total = entries.reduce((sum, entry) => sum + entry.bytes, 0)
  return total > SLOTS_MAX_BYTES ? { kind: 'too-large', total, max: SLOTS_MAX_BYTES } : null
}

/**
 * The parts that enter this step's system prompt, sorted by order (R2, R8): every slot, plus the included
 * sections of services where isOpen(registrationId) — the session's switch (sessionServices[sessionId][id]
 * ?? defaultOn, both read from the registry snapshot, synchronous) and the registration is still current.
 * Assumes checkSequence already passed for these inputs.
 */
export function composeSequence(
  slots: readonly ResolvedSlot[],
  services: readonly SessionServiceCopy[],
  isOpen: (registrationId: RegistrationId) => boolean,
): SequencePart[] {
  const parts: SequencePart[] = [
    ...slots.map((slot, index): SequencePart => ({ from: 'slot', index, source: slotSource(slot.recorded), content: slot.content, order: slot.recorded.order })),
    ...services.filter(service => isOpen(service.registrationId)).flatMap(service => service.sections.filter(section => section.include).map((section): SequencePart => ({
      from: 'service', registrationId: service.registrationId, name: service.name, sectionId: section.id, source: sectionSource(service.name, section.id), content: section.text, order: section.order,
    }))),
  ]
  return parts.sort((left, right) => left.order - right.order)
}

export const SEQUENCE_MESSAGES = {
  missingOrder: (where: string) => `${where} has no order`,
  badOrder: (where: string) => `${where}: order must be an integer from ${String(ORDER_MIN)} to ${String(ORDER_MAX)}`,
  duplicate: (order: number, first: string, second: string) => `order ${String(order)} is used by both ${first} and ${second}`,
  tooLarge: (total: number, max: number) => `the sections have ${String(total)} bytes; the limit is ${String(max)}`,
} as const

/** The fixed text of a problem. */
export function sequenceMessage(problem: SequenceProblem): string {
  switch (problem.kind) {
    case 'missing-order': return SEQUENCE_MESSAGES.missingOrder(problem.where)
    case 'bad-order': return SEQUENCE_MESSAGES.badOrder(problem.where)
    case 'duplicate-order': return SEQUENCE_MESSAGES.duplicate(problem.order, problem.first, problem.second)
    case 'too-large': return SEQUENCE_MESSAGES.tooLarge(problem.total, problem.max)
  }
}
