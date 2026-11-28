/**
 * The base probe: one request per session that measures what the system prompt
 * and the tool definitions cost, so cycle 0 is a measured cycle too.
 *
 * It is sent the moment the session's first `request/header` reaches the log
 * (the system prompt and the header are in the log only from then on), in
 * parallel with the first normal request, through `ctx.llm.stream()` without a
 * session id: its instruction and reply never enter the conversation. The
 * result is one DSH plugin record in the session log; the ledger reads only
 * that record.
 */

import type { SessionEventLike, TokenUsageLike } from './swap-ledger.js'
import { recordOf, totalInput } from './swap-ledger.js'

/** A DSH plugin record (appendPluginRecord, ignorable): never model-visible. */
export const BASE_PROBE_EVENT = 'plugin:watt-code/base-probe'
export const BASE_PROBE_INSTRUCTION = 'Reply with the single token ACK and nothing else.'
export const BASE_PROBE_MAX_OUTPUT_TOKENS = 8
export const BASE_PROBE_TIMEOUT_MS = 10_000

export type BaseProbeRecord =
  | { readonly v: 1, readonly status: 'ok', readonly input: number, readonly usage: TokenUsageLike, readonly provider: string, readonly model: string, readonly latencyMs: number }
  | { readonly v: 1, readonly status: 'failed', readonly reason: string, readonly latencyMs: number }

type StreamChunkLike =
  | { readonly type: 'usage', readonly usage: TokenUsageLike }
  | { readonly type: 'finish', readonly reason: { readonly kind: string, readonly failure?: { readonly code?: string } } }
  | { readonly type: 'block-start' | 'block-end' | 'text-delta' | 'reasoning-delta' | 'tool-call-delta' }

interface LlmLike {
  stream(options: Record<string, unknown>): AsyncIterable<StreamChunkLike>
  resolveModelInfo(provider: string, model: string, signal?: AbortSignal): Promise<{ readonly context?: { readonly contextWindow: number } }>
}

interface ProbeSessionLike {
  snapshotEvents(): readonly SessionEventLike[]
}

export interface AgentLike {
  readonly session: ProbeSessionLike
  readonly ctx: {
    get(name: 'llm'): LlmLike | undefined
    on(event: 'session/event', listener: (session: unknown, event: SessionEventLike) => void): () => void
  }
}

/** Sessions with a probe armed or running in this process; the ledger never reads this. */
const started = new WeakSet()

async function write(session: ProbeSessionLike, record: BaseProbeRecord): Promise<void> {
  // Resolved through the plugin's linked runtime modules; loaded on first use
  // so the pure swap modules import nothing from the harness.
  const name = '@deepseek-ai/dsh-session'
  const module = await import(name) as { appendPluginRecord(session: unknown, type: string, data: unknown): unknown }
  module.appendPluginRecord(session, BASE_PROBE_EVENT, record)
}

function hasBoundary(events: readonly SessionEventLike[]): boolean {
  return events.some(event => event.type === 'assistant/message' && recordOf(event.data).usage !== undefined)
}

async function probe(llm: LlmLike, session: ProbeSessionLike, header: Record<string, unknown>): Promise<BaseProbeRecord> {
  const begun = Date.now()
  const failed = (reason: string): BaseProbeRecord => ({ v: 1, status: 'failed', reason, latencyMs: Date.now() - begun })
  const config = recordOf(header.config)
  const system = session.snapshotEvents().filter(event => event.type === 'system/message').at(-1)
  const systemMessage = recordOf(recordOf(system?.data).message)
  const hasSystem = Array.isArray(systemMessage.content) && systemMessage.content.length > 0
  try {
    let usage: TokenUsageLike | undefined
    const stream = llm.stream({
      ...config,
      maxTokens: BASE_PROBE_MAX_OUTPUT_TOKENS,
      ...header.tools === undefined ? {} : { tools: header.tools },
      messages: [
        ...hasSystem ? [systemMessage] : [],
        { role: 'user', content: [{ type: 'text', text: BASE_PROBE_INSTRUCTION }] },
      ],
      signal: AbortSignal.timeout(BASE_PROBE_TIMEOUT_MS),
    })
    for await (const chunk of stream) {
      if (chunk.type === 'usage') usage = chunk.usage
      if (chunk.type === 'finish' && (chunk.reason.kind === 'error' || chunk.reason.kind === 'aborted')) {
        return failed(chunk.reason.failure?.code ?? chunk.reason.kind)
      }
    }
    if (usage === undefined) return failed('no usage')
    return {
      v: 1,
      status: 'ok',
      input: totalInput(usage),
      usage,
      provider: String(config.provider),
      model: String(config.model),
      latencyMs: Date.now() - begun,
    }
  } catch (error) {
    return failed(error instanceof Error ? error.name : 'error')
  }
}

/** Called in the agent/pre-step listener; never waits for the result. */
export function ensureBaseProbe(agent: AgentLike): void {
  const session = agent.session
  if (started.has(session)) return
  const events = session.snapshotEvents()
  if (events.some(event => event.type === BASE_PROBE_EVENT)) return
  started.add(session)
  if (hasBoundary(events)) {
    // A first reply without a result and without a running probe (a restart): no request is sent.
    void write(session, { v: 1, status: 'failed', reason: 'lost', latencyMs: 0 }).catch(() => undefined)
    return
  }
  const stop = agent.ctx.on('session/event', (eventSession, event) => {
    if (eventSession !== session || event.type !== 'request/header') return
    stop()
    const llm = agent.ctx.get('llm')
    const header = recordOf(recordOf(event.data).header)
    void (llm === undefined
      ? Promise.resolve<BaseProbeRecord>({ v: 1, status: 'failed', reason: 'no llm service', latencyMs: 0 })
      : probe(llm, session, header)
    ).then(record => write(session, record)).catch(() => undefined)
  })
}
