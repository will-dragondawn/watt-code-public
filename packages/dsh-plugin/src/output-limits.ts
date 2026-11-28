/**
 * The global output limits setting, in its own storage domain
 * (`watt_code_output_limits`, version 1) next to the runtime registry. The
 * domain's schema accepts any stored value and this module validates it:
 * a damaged record must not stop the domain from opening, it only makes
 * execute_code fall back to the defaults until valid limits are set again.
 */

import type { OutputLimits } from './runtime-protocol.js'
import { DEFAULT_OUTPUT_LIMITS, parseOutputLimits, schemaOf } from './runtime-protocol.js'
import type { StorageDomainLike } from './runtime-registry.js'

export const OUTPUT_LIMITS_DOMAIN_NAME = 'watt_code_output_limits'
export const OUTPUT_LIMITS_DOMAIN_VERSION = 1

const DOMAIN_SPEC = {
  name: OUTPUT_LIMITS_DOMAIN_NAME,
  version: OUTPUT_LIMITS_DOMAIN_VERSION,
  global: {
    // Validated by read(); the domain itself must not refuse a damaged record.
    schema: schemaOf((value: unknown) => value),
    initial: DEFAULT_OUTPUT_LIMITS,
  },
  tables: {},
}

/** What a read found: valid limits, or the defaults plus why the stored record was refused. */
export type LimitsRead = { limits: OutputLimits, error: null } | { limits: OutputLimits, error: string }

export class OutputLimitsStore {
  private constructor(private readonly domain: { global: { get(): unknown, set(value: unknown): Promise<void> } }) {}

  static async open(storage: StorageDomainLike): Promise<OutputLimitsStore> {
    return new OutputLimitsStore(await storage.open(DOMAIN_SPEC))
  }

  read(): LimitsRead {
    try {
      return { limits: parseOutputLimits(this.domain.global.get()), error: null }
    } catch (error) {
      const reason = error instanceof Error ? error.message : String(error)
      return { limits: DEFAULT_OUTPUT_LIMITS, error: `the stored output limits are invalid (${reason}); the defaults are in use` }
    }
  }

  /** Validate and store; a valid write replaces a damaged record. */
  async set(limits: unknown): Promise<OutputLimits> {
    const parsed = parseOutputLimits(limits)
    await this.domain.global.set(parsed)
    return parsed
  }
}
