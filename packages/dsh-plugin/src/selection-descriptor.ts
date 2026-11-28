/**
 * Hand-written descriptors for the plugin-owned change streams. `manage`
 * remains the only command entry; the selection stream tells a client "your
 * selection changed, refresh and lock the composer", the jobs stream "a job
 * list changed, read it again".
 */

import { parseJobsChanged, parseRuntimesChanged, type SelectionChanged } from './runtime-protocol.js'
import { WATT_CODE_REMOTE_NAMESPACE, WATT_CODE_REMOTE_SERVICE } from './remote-descriptor.js'

const STRING_CODEC = {
  mode: 'strict' as const,
  typeSymbol: 'string',
  create: () => ({ parse: (value: unknown) => {
    if (typeof value !== 'string') throw new TypeError('sessionId must be a string')
    return value
  } }),
}

const SELECTION_CODEC = {
  mode: 'strict' as const,
  typeSymbol: 'SelectionChanged',
  create: () => ({ parse: (value: unknown) => {
    if (typeof value !== 'object' || value === null) throw new TypeError('selection change must be an object')
    const record = value as Record<string, unknown>
    if (record.v !== 1 || typeof record.sessionId !== 'string') throw new TypeError('selection change is malformed')
    if (record.current !== null && typeof record.current !== 'string') throw new TypeError('selection change current is malformed')
    return { v: 1, sessionId: record.sessionId, current: record.current as SelectionChanged['current'] } satisfies SelectionChanged
  } }),
}

const RUNTIMES_CODEC = {
  mode: 'strict' as const,
  typeSymbol: 'RuntimesChanged',
  create: () => ({ parse: parseRuntimesChanged }),
}

const JOBS_CODEC = {
  mode: 'strict' as const,
  typeSymbol: 'JobsChanged',
  create: () => ({ parse: parseJobsChanged }),
}

/** Descriptor for `wattCodeRuntime.watchJobs`: "a job list changed, read it again". */
export function jobsDescriptor(): {
  id: string
  service: string
  namespace: string
  method: string
  mode: 'stream'
  invocation: { kind: 'direct' }
  parameters: readonly []
  cancellation: { parameter: 'signal' }
  result: typeof JOBS_CODEC
} {
  return {
    id: 'watt-code-dsh-plugin#wattCodeRuntime/watchJobs',
    service: WATT_CODE_REMOTE_SERVICE,
    namespace: WATT_CODE_REMOTE_NAMESPACE,
    method: 'watchJobs',
    mode: 'stream',
    invocation: { kind: 'direct' },
    parameters: [],
    cancellation: { parameter: 'signal' },
    result: JOBS_CODEC,
  }
}

/** Descriptor for `wattCodeRuntime.watchSelection`. */
export function selectionDescriptor(): {
  id: string
  service: string
  namespace: string
  method: string
  mode: 'stream'
  invocation: { kind: 'direct' }
  parameters: readonly { name: string, wire: string, source: 'json', codec: typeof STRING_CODEC }[]
  cancellation: { parameter: 'signal' }
  result: typeof SELECTION_CODEC
} {
  return {
    id: 'watt-code-dsh-plugin#wattCodeRuntime/watchSelection',
    service: WATT_CODE_REMOTE_SERVICE,
    namespace: WATT_CODE_REMOTE_NAMESPACE,
    method: 'watchSelection',
    mode: 'stream',
    invocation: { kind: 'direct' },
    parameters: [{ name: 'sessionId', wire: 'sessionId', source: 'json', codec: STRING_CODEC }],
    cancellation: { parameter: 'signal' },
    result: SELECTION_CODEC,
  }
}

/** Descriptor for `wattCodeRuntime.watchRuntimes`: "the runtime set changed, read the list again". */
export function runtimesDescriptor(): {
  id: string
  service: string
  namespace: string
  method: string
  mode: 'stream'
  invocation: { kind: 'direct' }
  parameters: readonly []
  cancellation: { parameter: 'signal' }
  result: typeof RUNTIMES_CODEC
} {
  return {
    id: 'watt-code-dsh-plugin#wattCodeRuntime/watchRuntimes',
    service: WATT_CODE_REMOTE_SERVICE,
    namespace: WATT_CODE_REMOTE_NAMESPACE,
    method: 'watchRuntimes',
    mode: 'stream',
    invocation: { kind: 'direct' },
    parameters: [],
    cancellation: { parameter: 'signal' },
    result: RUNTIMES_CODEC,
  }
}
