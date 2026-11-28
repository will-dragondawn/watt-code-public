/**
 * Saves swap-setting edits one field at a time, in order. Each save is built
 * on the settings the host last confirmed at the moment it runs, not on what
 * the form held when the edit was made, so two quick edits to different
 * fields both survive whatever the timing of the replies.
 */

import type { SwapSettings } from '../swap-plan.js'
import { parseSwapSettings } from '../swap-plan.js'

export type SwapField = 'highPercent' | 'lowPercent' | 'keepCycles'

export type SendResult =
  | { readonly ok: true, readonly settings: SwapSettings }
  | { readonly ok: false, readonly invalid: boolean, readonly message: string }

export type SaveOutcome =
  | { readonly kind: 'saved' | 'unchanged', readonly settings: SwapSettings }
  /** Refused by the same check the host applies, here or there. */
  | { readonly kind: 'invalid', readonly settings: SwapSettings }
  | { readonly kind: 'failed', readonly settings: SwapSettings, readonly message: string }

export interface SwapSaver {
  /** The settings the host last confirmed. */
  current(): SwapSettings
  save(field: SwapField, value: number): Promise<SaveOutcome>
}

export function createSwapSaver(initial: SwapSettings, send: (settings: SwapSettings) => Promise<SendResult>): SwapSaver {
  let confirmed = initial
  let tail: Promise<unknown> = Promise.resolve()
  const run = async (field: SwapField, value: number): Promise<SaveOutcome> => {
    if (value === confirmed[field]) return { kind: 'unchanged', settings: confirmed }
    let next: SwapSettings
    try {
      next = parseSwapSettings({ ...confirmed, [field]: value })
    } catch {
      return { kind: 'invalid', settings: confirmed }
    }
    try {
      const reply = await send(next)
      if (reply.ok) {
        confirmed = reply.settings
        return { kind: 'saved', settings: confirmed }
      }
      return reply.invalid ? { kind: 'invalid', settings: confirmed } : { kind: 'failed', settings: confirmed, message: reply.message }
    } catch (cause) {
      return { kind: 'failed', settings: confirmed, message: String(cause) }
    }
  }
  return {
    current: () => confirmed,
    save(field, value) {
      const result = tail.then(() => run(field, value))
      tail = result
      return result
    },
  }
}
