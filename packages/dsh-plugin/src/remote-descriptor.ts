/**
 * Shared Remote descriptor for `wattCodeRuntime.manage`.
 *
 * The target DSH normally generates this artifact from a workspace package's
 * Typert face; this project is an external plugin, so the same descriptor is
 * written by hand once and used by both faces (host registration and client
 * mount). Codecs only need `parse`, which storage/gateway call.
 */

import type { ManagementReply, ManagementRequest } from './runtime-protocol.js'
import { parseManagementReply, parseManagementRequest } from './runtime-protocol.js'

export const WATT_CODE_REMOTE_PACKAGE = 'watt-code-dsh-plugin'
export const WATT_CODE_REMOTE_SERVICE = 'wattCodeRuntimeRpc'
export const WATT_CODE_REMOTE_NAMESPACE = 'wattCodeRuntime'
export const WATT_CODE_REMOTE_METHOD = 'manage'

interface Codec {
  mode: 'strict'
  typeSymbol: string
  create: () => { parse(value: unknown): unknown }
}

const requestCodec: Codec = {
  mode: 'strict',
  typeSymbol: 'ManagementRequest',
  create: () => ({ parse: value => parseManagementRequest(value) }),
}

const replyCodec: Codec = {
  mode: 'strict',
  typeSymbol: 'ManagementReply',
  create: () => ({ parse: value => parseManagementReply(value) }),
}

/** One invocation descriptor shared by the host contribution and the client mount. */
export function manageDescriptor(): {
  id: string
  service: string
  namespace: string
  method: string
  invocation: { kind: 'direct' }
  parameters: readonly { name: string, wire: string, source: 'json', codec: Codec }[]
  result: Codec
} {
  return {
    id: `${WATT_CODE_REMOTE_PACKAGE}#${WATT_CODE_REMOTE_NAMESPACE}/${WATT_CODE_REMOTE_METHOD}`,
    service: WATT_CODE_REMOTE_SERVICE,
    namespace: WATT_CODE_REMOTE_NAMESPACE,
    method: WATT_CODE_REMOTE_METHOD,
    invocation: { kind: 'direct' },
    parameters: [{ name: 'request', wire: 'request', source: 'json', codec: requestCodec }],
    result: replyCodec,
  }
}

/** Host contribution, registered through `ctx.typert.register`. */
export function hostContribution(): {
  package: string
  face: 'host'
  schemas: readonly unknown[]
  model: { services: readonly unknown[], events: readonly unknown[], objects: readonly unknown[] }
  invocations: readonly ReturnType<typeof manageDescriptor>[]
} {
  return {
    package: WATT_CODE_REMOTE_PACKAGE,
    face: 'host',
    schemas: [],
    model: { services: [], events: [], objects: [] },
    invocations: [manageDescriptor()],
  }
}

/** Client mount contribution for `ctx.remote.$mount`. */
export function clientContribution(): {
  package: string
  descriptors: readonly ReturnType<typeof manageDescriptor>[]
} {
  return {
    package: WATT_CODE_REMOTE_PACKAGE,
    descriptors: [manageDescriptor()],
  }
}

/** Structural management call surface used by the panel. */
export interface WattCodeRemote {
  readonly wattCodeRuntime: {
    manage(request: ManagementRequest): Promise<ManagementReply>
  }
}
