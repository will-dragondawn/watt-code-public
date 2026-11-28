/**
 * One fixed line at the start of every execute_code result: the measured input of the
 * request that produced the code (so before this step's reply and output) and the
 * context window. Added 2026-11-26 so the model reads real numbers instead of guessing
 * how much context is left.
 */

import { foldLedger, recordOf, totalInput } from './swap-ledger.js'
import type { SessionEventLike } from './swap-ledger.js'

const lines = new WeakMap<object, string>()

const count = (n: number): string => n.toLocaleString('en-US')

/**
 * The line for one execute_code call, or null when the latest assistant message is
 * not the one that made this call, or its usage or the window is unknown.
 */
export function contextLine(events: readonly SessionEventLike[], rootCallId: string | undefined): string | null {
  if (rootCallId === undefined) return null
  const latest = [...events].reverse().find(event => event.type === 'assistant/message')
  if (latest === undefined) return null
  const data = recordOf(latest.data)
  const content = recordOf(data.message).content
  const ownsCall = Array.isArray(content) && content.some(block => {
    const { type, id } = recordOf(block)
    return type === 'tool-call' && id === rootCallId
  })
  const usage = recordOf(data.usage)
  if (!ownsCall || typeof usage.inputTokens !== 'number') return null
  const window = foldLedger(events).contextWindow
  if (window === null) return null
  return `[context at the start of this step: ${count(totalInput(usage as { inputTokens: number }))} / ${count(window)} tokens]`
}

export function rememberContextLine(exec: object, line: string | null): void {
  if (line !== null) lines.set(exec, line)
}

export function contextLineOf(exec: object): string | undefined {
  return lines.get(exec)
}
