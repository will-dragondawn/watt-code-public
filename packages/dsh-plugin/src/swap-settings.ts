/**
 * The global swap-out settings (high watermark, low watermark, cycles kept),
 * in their own storage domain. Stored the way the output limits are: the
 * domain accepts any value and this module validates it, so a damaged record
 * only makes the swap fall back to the defaults until valid settings are set.
 */

import { schemaOf } from './runtime-protocol.js'
import type { StorageDomainLike } from './runtime-registry.js'
import type { SwapSettings } from './swap-plan.js'
import { DEFAULT_SWAP_SETTINGS, parseSwapSettings } from './swap-plan.js'

export const SWAP_SETTINGS_DOMAIN_NAME = 'watt_code_context_swap'
export const SWAP_SETTINGS_DOMAIN_VERSION = 1

const DOMAIN_SPEC = {
  name: SWAP_SETTINGS_DOMAIN_NAME,
  version: SWAP_SETTINGS_DOMAIN_VERSION,
  global: {
    // Validated by read(); the domain itself must not refuse a damaged record.
    schema: schemaOf((value: unknown) => value),
    initial: DEFAULT_SWAP_SETTINGS,
  },
  tables: {},
}

/** What a read found: valid settings, or the defaults plus why the stored record was refused. */
export interface SwapSettingsRead {
  readonly settings: SwapSettings
  readonly error: string | null
}

export class SwapSettingsStore {
  private constructor(private readonly domain: { global: { get(): unknown, set(value: unknown): Promise<void> } }) {}

  static async open(storage: StorageDomainLike): Promise<SwapSettingsStore> {
    return new SwapSettingsStore(await storage.open(DOMAIN_SPEC))
  }

  read(): SwapSettingsRead {
    try {
      return { settings: parseSwapSettings(this.domain.global.get()), error: null }
    } catch (error) {
      const reason = error instanceof Error ? error.message : String(error)
      return { settings: DEFAULT_SWAP_SETTINGS, error: `the stored swap settings are invalid (${reason}); the defaults are in use` }
    }
  }

  /** Validate and store; a valid write replaces a damaged record. */
  async set(settings: unknown): Promise<SwapSettings> {
    const parsed = parseSwapSettings(settings)
    await this.domain.global.set(parsed)
    return parsed
  }
}
