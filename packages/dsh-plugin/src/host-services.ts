/**
 * Host services (host-services R1, R6, R8): functions a DSH plugin offers in
 * the host process. A registered `kind: 'host'` service is answered here by
 * the relay instead of being forwarded; to the runtime it is one more MCP
 * address. Offers live in memory only, for the offering plugin's lifetime.
 */

import { serviceNameProblem } from './runtime-protocol.js'

/** Where a service hands out its instructions: a key of the `_meta` of its tools/list result (service-instructions R1). */
export const INSTRUCTIONS_KEY = 'com.dragon-dawn-workshop/instructions'

export type JsonObject = { [key: string]: unknown }

export interface HostCallContext {
  /** The session the calling runtime is bound to; null when unbound (R7). */
  sessionId: string | null
}

export interface HostFunction {
  /** The MCP tool name; the runtime function is contract.function_name(name). */
  name: string
  description: string
  /** JSON Schema of the one request object. */
  inputSchema: JsonObject
  /** JSON Schema of the result object; required: every host function returns an object (R8). */
  outputSchema: JsonObject
  handler(args: JsonObject, context: HostCallContext): Promise<JsonObject>
}

export interface HostSectionOffer { id: string, title: string, text: string }

export interface HostServiceOffer {
  /** Same rules as a URL service name (service-use R1); also `svc.<name>`. */
  name: string
  description: string
  functions: HostFunction[]
  /** Optional; not checked here, the scan judges it (service-instructions R6). */
  sections?: HostSectionOffer[]
}

/** What the panel shows for an addable offer (R2). */
export interface HostOfferListing { name: string, description: string }

export const HOST_SERVICE_MESSAGES = {
  badName: (problem: string) => `host service name is not usable: ${problem}`,
  offeredAgain: (name: string) => `host service "${name}" is already provided by another plugin`,
  duplicateFunction: (name: string, fn: string) => `host service "${name}" lists function "${fn}" twice`,
  notOffered: (name: string) => `no plugin provides a host service named "${name}"`,
  unknownFunction: (fn: string) => `unknown function "${fn}"`,
  unsupportedMethod: (method: string) => `method "${method}" is not supported`,
  badRequest: 'the request is not a valid host service request',
  nonObject: 'the host service returned a non-object result',
  notJson: 'the host service returned a result that is not JSON',
  failed: 'the host service failed',
}

/** The current offers; memory only. */
export class HostOffers {
  /**
   * name -> the entry of the one current offer; an entry object, so a dispose
   * removes only its own. The name is the one read at registration: a plugin
   * that later changes its offer object's `name` changes nothing here.
   */
  private readonly offers = new Map<string, { offer: HostServiceOffer }>()
  private readonly listeners = new Set<() => void>()

  /** R1: throws Error(HOST_SERVICE_MESSAGES.*) on a bad name, a second offer of a name, an exactly repeated function name. */
  offer(offer: HostServiceOffer): () => void {
    const name = offer.name
    const problem = serviceNameProblem(name)
    if (problem !== null) throw new Error(HOST_SERVICE_MESSAGES.badName(problem))
    if (this.offers.has(name)) throw new Error(HOST_SERVICE_MESSAGES.offeredAgain(name))
    const seen = new Set<string>()
    for (const fn of offer.functions) {
      if (seen.has(fn.name)) throw new Error(HOST_SERVICE_MESSAGES.duplicateFunction(name, fn.name))
      seen.add(fn.name)
    }
    const entry = { offer }
    this.offers.set(name, entry)
    this.emit()
    return () => {
      if (this.offers.get(name) !== entry) return
      this.offers.delete(name)
      this.emit()
    }
  }

  /** The offer under a registered name, carrying that name whatever the plugin's object says now. */
  get(name: string): HostServiceOffer | undefined {
    const entry = this.offers.get(name)
    return entry === undefined ? undefined : { ...entry.offer, name }
  }

  list(): HostOfferListing[] {
    return [...this.offers].map(([name, { offer }]) => ({ name, description: offer.description }))
  }

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }

  private emit(): void {
    for (const listener of this.listeners) listener()
  }
}

/** R8: a non-null, non-array `typeof 'object'` value. */
function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function idOf(body: unknown): string | number | null {
  const id = isPlainObject(body) ? body.id : undefined
  return typeof id === 'string' || typeof id === 'number' ? id : null
}

/** The relay's error code for its own answers (service-relay). */
const ERROR_CODE = -32000

/**
 * R6, R8: answer one parsed JSON-RPC request body for an offer. Never throws:
 * the handler is called inside try (a synchronous throw counts), the result is
 * checked with isPlainObject (non-null, non-array, typeof 'object') and
 * JSON.stringify'd inside try; every outcome is a JSON-RPC response object.
 */
export async function answerHost(offer: HostServiceOffer, body: unknown, context: HostCallContext): Promise<JsonObject> {
  const id = idOf(body)
  const error = (message: string): JsonObject => ({ jsonrpc: '2.0', id, error: { code: ERROR_CODE, message } })
  const result = (value: JsonObject): JsonObject => ({ jsonrpc: '2.0', id, result: value })
  const toolError = (text: string): JsonObject => result({ content: [{ type: 'text', text }], isError: true })
  if (!isPlainObject(body) || typeof body.method !== 'string') return error(HOST_SERVICE_MESSAGES.badRequest)
  if (body.method === 'tools/list') {
    return result({
      tools: offer.functions.map(fn => ({ name: fn.name, description: fn.description, inputSchema: fn.inputSchema, outputSchema: fn.outputSchema })),
      _meta: {
        'io.modelcontextprotocol/serverInfo': { name: offer.name, description: offer.description },
        ...(offer.sections !== undefined && { [INSTRUCTIONS_KEY]: { v: 1, sections: offer.sections } }),
      },
    })
  }
  if (body.method !== 'tools/call') return error(HOST_SERVICE_MESSAGES.unsupportedMethod(body.method))
  const params = body.params
  if (!isPlainObject(params) || typeof params.name !== 'string' || !isPlainObject(params.arguments)) return error(HOST_SERVICE_MESSAGES.badRequest)
  const fn = offer.functions.find(candidate => candidate.name === params.name)
  if (fn === undefined) return error(HOST_SERVICE_MESSAGES.unknownFunction(params.name))
  let value: unknown
  try {
    value = await fn.handler(params.arguments, context)
  } catch (thrown) {
    return toolError(thrown instanceof Error ? thrown.message : HOST_SERVICE_MESSAGES.failed)
  }
  if (!isPlainObject(value)) return toolError(HOST_SERVICE_MESSAGES.nonObject)
  let text: string | undefined
  try {
    text = JSON.stringify(value)
  } catch {
    text = undefined
  }
  // A toJSON that returns undefined also leaves nothing to send.
  if (typeof text !== 'string') return toolError(HOST_SERVICE_MESSAGES.notJson)
  // Both halves come from this one serialization: getters and toJSON are not read again.
  const snapshot: unknown = JSON.parse(text)
  if (!isPlainObject(snapshot)) return toolError(HOST_SERVICE_MESSAGES.nonObject)
  return result({ content: [{ type: 'text', text }], structuredContent: snapshot })
}
