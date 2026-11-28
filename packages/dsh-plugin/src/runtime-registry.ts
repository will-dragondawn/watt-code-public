/**
 * Host-owned runtime registry: one storage-domain global (`watt-code-runtime`,
 * version 2) holds every runtime record and every session binding, so a
 * two-way binding commits in one durable write. Updates are serialized on the
 * host and validated before they are published.
 *
 * Version 1 is never migrated: its semantics (transferable, revived and
 * automatically rebuilt runtimes) cannot be inferred into the v2 lifecycle.
 * The storage domain refuses a stored v1 medium, and a v1 body that reaches
 * `parseRegistry` is rejected, so a v1 store is an explicit incompatibility
 * instead of an empty registry.
 */

import type { Registry } from './runtime-protocol.js'
import {
  emptyRegistry,
  parseRegistry,
  schemaOf,
} from './runtime-protocol.js'

// Storage unit names admit lowercase letters, digits and underscores (UNIT_NAME_RE),
// so the documented `watt-code-runtime` domain is spelled `watt_code_runtime` on the medium.
export const RUNTIME_DOMAIN_NAME = 'watt_code_runtime'
export const RUNTIME_DOMAIN_VERSION = 2

/** Storage-domain surface used here (structural, no target import). */
export interface StorageDomainLike {
  open(spec: unknown): Promise<{ global: { get(): unknown, set(value: unknown): Promise<void> }, close(): Promise<void> }>
}

const DOMAIN_SPEC = {
  name: RUNTIME_DOMAIN_NAME,
  version: RUNTIME_DOMAIN_VERSION,
  global: {
    schema: schemaOf(parseRegistry),
    initial: emptyRegistry(),
  },
  tables: {},
}

/** Serialized read-modify-write over the registry global. */
export class RegistryStore {
  private cache: Registry = emptyRegistry()
  private tail: Promise<unknown> = Promise.resolve()

  private constructor(private readonly domain: { global: { get(): unknown, set(value: unknown): Promise<void> } }) {}

  static async open(storage: StorageDomainLike): Promise<RegistryStore> {
    const domain = await storage.open(DOMAIN_SPEC)
    const store = new RegistryStore(domain)
    store.cache = parseRegistry(domain.global.get())
    return store
  }

  snapshot(): Registry {
    return this.cache
  }

  /** Apply one synchronous transform and publish it durably, serialized. */
  mutate(transform: (current: Registry) => Registry): Promise<Registry> {
    const job = this.tail.then(async () => {
      const next = parseRegistry(transform(this.cache))
      await this.domain.global.set(next)
      this.cache = next
      return next
    })
    this.tail = job.then(() => undefined, () => undefined)
    return job
  }
}
