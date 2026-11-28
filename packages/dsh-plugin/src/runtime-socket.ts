/**
 * JSONL control connection to one runtime process.
 *
 * Every request carries a fresh requestId; responses pair by that id, so an
 * execute result can interleave with control replies. Control calls use a
 * fixed deadline; an execute completion has none.
 */

import { randomUUID } from 'node:crypto'
import { connect, type Socket } from 'node:net'
import type {
  ExecutionId,
  Response,
  RuntimeId,
  StatusReply,
  JobEndedEvent,
  ServiceStaleEvent,
  JobId,
} from './runtime-protocol.js'
import {
  CONTROL_TIMEOUT_MS,
  RUNTIME_PROTOCOL_VERSION,
  ProtocolError,
  parseEventFrame,
  parseResponseFrame,
  parseStatus,
} from './runtime-protocol.js'

export class TimeoutError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'TimeoutError'
  }
}

export class IdentityError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'IdentityError'
  }
}

export class ConnectionClosedError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'ConnectionClosedError'
  }
}

interface Waiter {
  resolve: (response: Response) => void
  reject: (error: Error) => void
  timer?: NodeJS.Timeout
}

type RequestBody =
  | { type: 'hello' }
  | { type: 'status' }
  | { type: 'execute', executionId: ExecutionId, code: string, showMaxBytes: number, sessionId: string, services: string[] }
  | { type: 'interrupt', executionId: ExecutionId }
  | { type: 'stop' }
  | { type: 'kill_job', jobId: JobId }
  | { type: 'ack_job_notices', jobIds: JobId[] }

export class RuntimeConnection {
  private buffer = ''
  private readonly waiters = new Map<string, Waiter>()
  private closedError: Error | undefined
  private closedLocally = false
  private lostListener: (() => void) | undefined
  private jobEndedListener: ((event: JobEndedEvent) => void) | undefined
  private serviceStaleListener: ((service: string) => void) | undefined

  private constructor(
    private readonly socket: Socket,
    private readonly runtimeId: RuntimeId,
  ) {
    socket.setEncoding('utf8')
    // The host must be able to exit while a runtime it owns keeps running.
    socket.unref()
    socket.on('data', (chunk: string) => { this.onData(chunk) })
    socket.on('error', (error: Error) => { this.fail(new ConnectionClosedError(`runtime socket error: ${error.message}`)) })
    socket.on('close', () => {
      this.fail(new ConnectionClosedError('runtime socket closed'))
      if (!this.closedLocally) this.lostListener?.()
    })
  }

  /** Called once when the runtime side drops the connection (not on a local close). */
  onLost(listener: () => void): void {
    this.lostListener = listener
  }

  /** Called for every job_ended event the runtime pushes on this connection. */
  onJobEnded(listener: (event: JobEndedEvent) => void): void {
    this.jobEndedListener = listener
  }

  /** Called for every service_stale event the runtime pushes on this connection. */
  onServiceStale(listener: (service: string) => void): void {
    this.serviceStaleListener = listener
  }

  /** Whether this connection already failed or was closed. */
  get closed(): boolean {
    return this.closedError !== undefined
  }

  /** Connect and perform the hello/status handshake within the control deadline. */
  static async open(socketPath: string, runtimeId: RuntimeId): Promise<RuntimeConnection> {
    const socket = await new Promise<Socket>((resolve, reject) => {
      const pending = connect(socketPath)
      const timer = setTimeout(() => {
        pending.destroy()
        reject(new TimeoutError('runtime socket connect timed out'))
      }, CONTROL_TIMEOUT_MS)
      pending.once('connect', () => {
        clearTimeout(timer)
        resolve(pending)
      })
      pending.once('error', (error: Error) => {
        clearTimeout(timer)
        reject(error)
      })
    })
    const connection = new RuntimeConnection(socket, runtimeId)
    let hello
    try {
      hello = await connection.request({ type: 'hello' })
    } catch (error) {
      connection.close()
      throw error
    }
    if (hello.type === 'error') {
      connection.close()
      if (hello.code === 'IDENTITY_MISMATCH' || hello.code === 'VERSION_UNSUPPORTED') {
        throw new IdentityError(`runtime refused the handshake: ${hello.code}`)
      }
      throw new ProtocolError(`runtime refused the handshake: ${hello.code}`)
    }
    if (hello.type !== 'ok') {
      connection.close()
      throw new ProtocolError(`runtime answered hello with ${hello.type}`)
    }
    return connection
  }

  /** One request; resolves with its paired response. */
  request(frame: RequestBody, timeoutMs: number | null = CONTROL_TIMEOUT_MS): Promise<Response> {
    if (this.closedError !== undefined) return Promise.reject(this.closedError)
    const requestId = randomUUID()
    const payload = JSON.stringify({ v: RUNTIME_PROTOCOL_VERSION, requestId, runtimeId: this.runtimeId, ...frame })
    this.socket.ref()
    return new Promise<Response>((resolve, reject) => {
      const waiter: Waiter = { resolve, reject }
      if (timeoutMs !== null) {
        waiter.timer = setTimeout(() => {
          this.waiters.delete(requestId)
          reject(new TimeoutError(`runtime control request "${frame.type}" timed out`))
        }, timeoutMs)
      }
      this.waiters.set(requestId, waiter)
      try {
        this.socket.write(`${payload}\n`)
      } catch (error) {
        this.waiters.delete(requestId)
        if (waiter.timer !== undefined) clearTimeout(waiter.timer)
        reject(error instanceof Error ? error : new Error(String(error)))
      }
    })
  }

  async status(): Promise<StatusReply> {
    const response = await this.request({ type: 'status' })
    if (response.type !== 'status') throw new ProtocolError(`status request answered with ${response.type}`)
    return parseStatus({
      state: response.state, executionId: response.executionId, processGroupId: response.processGroupId,
      jobs: response.jobs, ended: response.ended,
    })
  }

  killJob(jobId: JobId): Promise<Response> {
    // The runtime blocks this request through the SIGTERM grace period.
    return this.request({ type: 'kill_job', jobId }, CONTROL_TIMEOUT_MS + 5000)
  }

  ackJobNotices(jobIds: JobId[]): Promise<Response> {
    return this.request({ type: 'ack_job_notices', jobIds })
  }

  execute(executionId: ExecutionId, code: string, showMaxBytes: number, sessionId: string, services: string[]): Promise<Response> {
    return this.request({ type: 'execute', executionId, code, showMaxBytes, sessionId, services }, null)
  }

  interrupt(executionId: ExecutionId): Promise<Response> {
    return this.request({ type: 'interrupt', executionId })
  }

  stop(): Promise<Response> {
    return this.request({ type: 'stop' })
  }

  close(): void {
    this.closedLocally = true
    this.fail(new ConnectionClosedError('connection closed locally'))
    this.socket.destroy()
  }

  private onData(chunk: string): void {
    this.buffer += chunk
    const lines = this.buffer.split('\n')
    this.buffer = lines.pop() ?? ''
    for (const line of lines) {
      if (line.trim() === '') continue
      let raw: unknown
      try {
        raw = JSON.parse(line)
      } catch {
        this.fail(new ProtocolError('runtime sent a non-JSON response frame'))
        this.socket.destroy()
        return
      }
      const requestId = typeof raw === 'object' && raw !== null && 'requestId' in raw
        ? raw.requestId
        : undefined
      if (requestId === null) {
        let event: JobEndedEvent | ServiceStaleEvent
        try {
          event = parseEventFrame(raw, this.runtimeId)
        } catch (error) {
          this.fail(error instanceof Error ? error : new ProtocolError(String(error)))
          this.socket.destroy()
          return
        }
        if (event.type === 'service_stale') this.serviceStaleListener?.(event.service)
        else this.jobEndedListener?.(event)
        continue
      }
      if (typeof requestId !== 'string') {
        this.fail(new ProtocolError('runtime response frame has no requestId'))
        this.socket.destroy()
        return
      }
      const waiter = this.waiters.get(requestId)
      if (waiter === undefined) continue
      let response: Response
      try {
        response = parseResponseFrame(raw, requestId, this.runtimeId)
      } catch (error) {
        this.fail(error instanceof Error ? error : new ProtocolError(String(error)))
        this.socket.destroy()
        return
      }
      this.waiters.delete(requestId)
      if (waiter.timer !== undefined) clearTimeout(waiter.timer)
      if (this.waiters.size === 0) this.socket.unref()
      waiter.resolve(response)
    }
  }

  private fail(error: Error): void {
    this.closedError ??= error
    for (const waiter of this.waiters.values()) {
      if (waiter.timer !== undefined) clearTimeout(waiter.timer)
      waiter.reject(error)
    }
    this.waiters.clear()
    this.socket.unref()
  }
}
