/**
 * The host's local relay for service calls (service-relay R4-R6, R10): one
 * unix socket under the fixed socket root. A runtime posts to
 * `/<runtimeId>/<name>/<registrationId>`, a scan process to
 * `/<name>/<registrationId>`. The relay looks the registration up, adds its
 * registered headers and, for a runtime bound to a session, the session id
 * (`X-Watt-Session-Id`, from the host's binding table), and passes the request
 * and the response through unchanged. Runtimes and scan processes reach
 * services only through it, so header values never enter them. A host service
 * (host-services R5) is not forwarded: the relay answers it in this process.
 *
 * The upstream leg uses node:http(s) (the plugin has no undici of its own),
 * set up to behave as the sketch's fetch would: no timeout (a call may be
 * silent for longer than any library default), service response headers up to
 * 1 MB, a compressed body decompressed, one connection per call. Back to the
 * client go only the status, Content-Type and the body as a stream. The
 * server side sets no timeout either and keeps Node's other defaults; bodies
 * are streamed both ways, never buffered, with no size limit.
 */

import { createHash, randomBytes } from 'node:crypto'
import { lstatSync, renameSync, rmSync } from 'node:fs'
import { createServer, request as httpRequest, type IncomingMessage, type Server, type ServerResponse } from 'node:http'
import { request as httpsRequest } from 'node:https'
import { join } from 'node:path'
import { createBrotliDecompress, createGunzip, createInflate } from 'node:zlib'
import type { Transform } from 'node:stream'
import type { ServiceRecord, UrlServiceRecord } from './runtime-protocol.js'
import type { HostServiceOffer } from './host-services.js'
import { HOST_SERVICE_MESSAGES, answerHost } from './host-services.js'
import { SESSION_HEADER, isHeaderValue } from './runtime-protocol.js'

/** The protocol headers a client sets that reach the service; everything else from the client is dropped. */
const FORWARDED = ['accept', 'content-type', 'mcp-protocol-version', 'mcp-method', 'mcp-name'] as const
/** The largest response head a service may send (service-relay R5). */
const UPSTREAM_MAX_HEADER_BYTES = 1024 * 1024
/** Content-Encoding values the relay undoes before passing the body on; a Map, so no inherited key ever matches. */
const DECODERS = new Map<string, () => Transform>([['gzip', createGunzip], ['x-gzip', createGunzip], ['deflate', createInflate], ['br', createBrotliDecompress]])

/**
 * The decoders for a Content-Encoding value, in the order to apply them (the
 * last coding applied first), or null when a coding is not one the relay
 * knows: then the body goes on as the service sent it, as fetch would do.
 */
export function decodersFor(contentEncoding: string | undefined): Array<() => Transform> | null {
  const codings = (contentEncoding ?? '').split(',').map(coding => coding.trim().toLowerCase()).filter(coding => coding !== '' && coding !== 'identity')
  const decoders = codings.map(coding => DECODERS.get(coding))
  if (decoders.some(decoder => decoder === undefined)) return null
  return (decoders as Array<() => Transform>).reverse()
}

export const RELAY_MESSAGES = {
  notRegistered: (name: string) => `service "${name}" is not registered`,
  registeredAgain: (name: string) => `service "${name}" was registered again; create a new runtime to use it`,
  missingCredential: (header: string) => `missing credential for header ${header}`,
  unreachable: 'cannot reach the service',
  notProvided: (name: string) => `service "${name}" is not provided by any plugin`,
}

/** `/opt/wc/relay-<first 12 hex of SHA-256(DSH_HOME)>.sock`: one relay per DSH home. */
export function relaySocketPath(socketRoot: string, dshHome: string): string {
  return join(socketRoot, `relay-${createHash('sha256').update(dshHome).digest('hex').slice(0, 12)}.sock`)
}

export interface RelayRegistry {
  /** The current registration of a name, or undefined when none. */
  service(name: string): ServiceRecord | undefined
  /** The registration's header values (lowercased name -> value), or null when its record is missing. */
  headerValues(service: UrlServiceRecord): Promise<Record<string, string> | null>
  /** The session a runtime is bound to, or undefined when it is bound to none. */
  sessionOf(runtimeId: string): string | undefined
  /** The current offer of a host service name, or undefined when no plugin provides it. */
  hostOffer(name: string): HostServiceOffer | undefined
}

export class ServiceRelay {
  private server: Server | undefined
  /** The inode of the socket this relay put at the path; only that one is ever removed. */
  private inode: number | undefined

  constructor(private readonly registry: RelayRegistry, readonly socketPath: string) {}

  /** Whether the relay is listening. */
  get running(): boolean {
    return this.server !== undefined
  }

  /**
   * Listen on a fresh name, then rename it onto the path, replacing whatever
   * is there (R6). Closing a unix-socket server unlinks the name it was bound
   * to; binding a name nobody else uses keeps a closing relay from removing
   * the socket of one that started after it.
   */
  async start(): Promise<void> {
    const fresh = `${this.socketPath}.${randomBytes(4).toString('hex')}`
    const server = createServer({ requestTimeout: 0, headersTimeout: 0 }, (req, res) => { this.handle(req, res).catch(() => { res.destroy() }) })
    await new Promise<void>((resolve, reject) => {
      server.once('error', reject)
      server.listen(fresh, () => { server.off('error', reject); resolve() })
    })
    try {
      renameSync(fresh, this.socketPath)
    } catch (error) {
      server.close()
      throw error
    }
    this.inode = lstatSync(this.socketPath).ino
    // The relay serves the host; it does not keep the host process alive by itself.
    server.unref()
    this.server = server
    process.once('exit', this.removeOwn)
  }

  /** Remove the path if it is still this relay's socket; also run when the process exits without disposal. */
  private readonly removeOwn = (): void => {
    try {
      if (lstatSync(this.socketPath).ino === this.inode) rmSync(this.socketPath)
    } catch { /* already gone */ }
  }

  /** Stop accepting, cut open calls and remove the socket. */
  async close(): Promise<void> {
    const server = this.server
    this.server = undefined
    if (server === undefined) return
    process.off('exit', this.removeOwn)
    // The name goes first and synchronously: a disposal that does not wait still leaves no socket.
    this.removeOwn()
    server.closeAllConnections()
    await new Promise<void>((resolve) => { server.close(() => { resolve() }) })
  }

  private async handle(req: IncomingMessage, res: ServerResponse): Promise<void> {
    // A runtime's request starts with its id; a scan process has none.
    const match = /^(?:\/(rt1_[^/]+))?\/([^/]+)\/([^/]+)$/.exec(req.url ?? '')
    if (req.method !== 'POST') { plain(req, res, 405, 'method not allowed'); return }
    if (match === null) { plain(req, res, 404, 'not found'); return }
    const runtimeId = match[1]
    const name = decodeURIComponent(match[2] ?? '')
    const registrationId = decodeURIComponent(match[3] ?? '')
    const record = this.registry.service(name)
    if (record === undefined) { refuse(req, res, RELAY_MESSAGES.notRegistered(name)); return }
    if (record.registrationId !== registrationId) { refuse(req, res, RELAY_MESSAGES.registeredAgain(name)); return }
    if (record.kind === 'host') { await this.answerHostRequest(req, res, name, registrationId, runtimeId); return }
    const headers: Record<string, string> = {}
    for (const key of FORWARDED) {
      const value = req.headers[key]
      if (typeof value === 'string') headers[key] = value
    }
    if (record.headers.length > 0) {
      const values = await this.registry.headerValues(record).catch(() => null)
      // The client may have gone away while the credentials were read: then no call is made.
      if (req.destroyed || res.destroyed) return
      for (const header of record.headers) {
        const value = values?.[header.name.toLowerCase()]
        if (typeof value !== 'string' || value === '') { refuse(req, res, RELAY_MESSAGES.missingCredential(header.name)); return }
        headers[header.name.toLowerCase()] = value
      }
    }
    // R10: from the binding table only; a client's own header of that name is never forwarded.
    const session = runtimeId === undefined ? undefined : this.registry.sessionOf(runtimeId)
    if (session !== undefined && isHeaderValue(session)) {
      headers[SESSION_HEADER.toLowerCase()] = session
    }
    forward(req, res, record.url, headers)
  }

  /**
   * host-services R5, R7, R9: answer in this process. The registration and the
   * offer are looked up again after the whole body arrived: a service removed
   * or registered again meanwhile gets the relay's usual refusal, and a plugin
   * disposed meanwhile gets notProvided, never another handler. Always ends
   * with one JSON-RPC reply; a client gone meanwhile just drops it.
   */
  private async answerHostRequest(req: IncomingMessage, res: ServerResponse, name: string, registrationId: string, runtimeId: string | undefined): Promise<void> {
    let raw: Buffer
    try {
      raw = await readBody(req)
    } catch {
      res.destroy()
      return
    }
    // Only res tells: a request read to its end counts as destroyed by itself.
    if (res.destroyed) return
    let body: unknown
    try {
      body = JSON.parse(raw.toString('utf8'))
    } catch {
      jsonRpcError(res, null, HOST_SERVICE_MESSAGES.badRequest)
      return
    }
    const current = this.registry.service(name)
    if (current === undefined) { jsonRpcError(res, idOf(raw), RELAY_MESSAGES.notRegistered(name)); return }
    if (current.registrationId !== registrationId || current.kind !== 'host') { jsonRpcError(res, idOf(raw), RELAY_MESSAGES.registeredAgain(name)); return }
    const offer = this.registry.hostOffer(name)
    if (offer === undefined) { jsonRpcError(res, idOf(raw), RELAY_MESSAGES.notProvided(name)); return }
    const sessionId = runtimeId === undefined ? null : this.registry.sessionOf(runtimeId) ?? null
    const reply = await answerHost(offer, body, { sessionId })
    // oxlint-disable-next-line typescript/no-unnecessary-condition -- the await above can flip it
    if (res.destroyed) return
    res.writeHead(200, { 'content-type': 'application/json' })
    res.end(JSON.stringify(reply))
  }
}

function readBody(req: IncomingMessage): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = []
    req.on('data', (chunk: Buffer) => { chunks.push(chunk) })
    req.on('end', () => { resolve(Buffer.concat(chunks)) })
    req.on('error', reject)
    // A client gone before the end: no end comes; a later reject is a no-op after resolve.
    req.on('close', () => { reject(new Error('the client went away')) })
  })
}

/**
 * Pass one request on and its response back. The request body starts to flow
 * only once the connection to the service stands: if the service cannot be
 * reached the body is still unread, and the relay answers with its id.
 */
function forward(req: IncomingMessage, res: ServerResponse, url: string, headers: Record<string, string>): void {
  const target = new URL(url)
  const options = { method: 'POST', headers, agent: false as const, maxHeaderSize: UPSTREAM_MAX_HEADER_BYTES }
  const upstream = (target.protocol === 'https:' ? httpsRequest : httpRequest)(target, options, (reply) => {
    // Everything here concerns this request only; nothing thrown may reach the host process.
    try {
      const head: Record<string, string> = {}
      const kind = reply.headers['content-type']
      if (kind !== undefined) head['content-type'] = kind
      res.writeHead(reply.statusCode ?? 502, head)
      reply.on('error', () => { res.destroy() })
      reply.on('aborted', () => { res.destroy() })
      // Content-Encoding is not passed on, so the body goes on decoded.
      let body: NodeJS.ReadableStream = reply
      for (const decoder of decodersFor(reply.headers['content-encoding']) ?? []) {
        const next = decoder()
        next.on('error', () => { res.destroy() })
        body = body.pipe(next)
      }
      body.pipe(res)
    } catch {
      upstream.destroy()
      res.destroy()
    }
  })
  let connected = false
  upstream.on('socket', (socket) => {
    const connectEvent = target.protocol === 'https:' ? 'secureConnect' : 'connect'
    const start = (): void => { connected = true; req.pipe(upstream) }
    if ((socket as { connecting?: boolean }).connecting === false) start()
    else socket.once(connectEvent, start)
  })
  upstream.on('error', () => {
    if (res.headersSent) { res.destroy(); return }
    // Not connected: the body is unread and gives the id. Connected but no answer: the body went on.
    if (!connected) refuse(req, res, RELAY_MESSAGES.unreachable)
    else jsonRpcError(res, null, RELAY_MESSAGES.unreachable)
  })
  // The client went away: drop the upstream call at once (R5).
  res.on('close', () => { if (!res.writableFinished) upstream.destroy() })
}

/**
 * One of the relay's own answers: HTTP 200 with a JSON-RPC error carrying the
 * request's id. The body is not going anywhere, so it is read whole for its id.
 */
function refuse(req: IncomingMessage, res: ServerResponse, message: string): void {
  const chunks: Buffer[] = []
  req.on('data', (chunk: Buffer) => { chunks.push(chunk) })
  req.on('end', () => { jsonRpcError(res, idOf(Buffer.concat(chunks)), message) })
  req.on('error', () => { res.destroy() })
}

function plain(req: IncomingMessage, res: ServerResponse, status: number, text: string): void {
  req.resume() // drained, so the client can finish sending before it reads the answer
  res.writeHead(status, { 'content-type': 'text/plain; charset=utf-8' })
  res.end(text)
}

function idOf(body: Buffer): string | number | null {
  try {
    const id = (JSON.parse(body.toString('utf8')) as { id?: unknown }).id
    return typeof id === 'string' || typeof id === 'number' ? id : null
  } catch {
    return null
  }
}

function jsonRpcError(res: ServerResponse, id: string | number | null, message: string): void {
  res.writeHead(200, { 'content-type': 'application/json' })
  res.end(JSON.stringify({ jsonrpc: '2.0', id, error: { code: -32000, message } }))
}
