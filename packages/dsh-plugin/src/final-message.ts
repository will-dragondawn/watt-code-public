/**
 * The one rule for reading a turn's conclusion out of a complete/give_up call.
 *
 * Pure: no React, DOM or host dependency, so it runs directly under Node. It
 * accepts exactly what the backend's expectSingleString accepts; a call the
 * backend would refuse is never shown as a conclusion.
 */

export type FinalOutcome = 'complete' | 'give_up'

/** Key of the presentation meta on a successful complete/give_up result: the host writes it, the client claims results by it. */
export const FINAL_META_KEY = 'wattCodeFinal'

/** Each exit tool's only parameter; the same names src/index.ts registers (a test checks both agree). */
export const FINAL_FIELDS: Readonly<Record<FinalOutcome, string>> = {
  complete: 'content',
  give_up: 'preamble',
}

export interface FinalCallLike {
  readonly name: string
  /** The tool call's raw JSON arguments. */
  readonly argsRaw: string | undefined
  /** The call ended in an error. */
  readonly isError?: boolean
}

export interface FinalMessage {
  readonly outcome: FinalOutcome
  /** Verbatim: not trimmed, not truncated. */
  readonly text: string
}

function isOutcome(name: string): name is FinalOutcome {
  return name === 'complete' || name === 'give_up'
}

export function visibleFinalMessage(call: FinalCallLike): FinalMessage | undefined {
  if (!isOutcome(call.name) || call.isError === true || call.argsRaw === undefined) return undefined
  let parsed: unknown
  try {
    parsed = JSON.parse(call.argsRaw)
  } catch {
    return undefined
  }
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) return undefined
  const field = FINAL_FIELDS[call.name]
  const keys = Object.keys(parsed)
  if (keys.length !== 1 || keys[0] !== field) return undefined
  const text = (parsed as Record<string, unknown>)[field]
  return typeof text === 'string' ? { outcome: call.name, text } : undefined
}
