/**
 * Background job notices, delivered by the host (one instance per process), so
 * each ended job reaches the session its runtime is bound to exactly once,
 * however many presets carry the Watt Code plugin (preset-agnostic R3).
 *
 * One per ended job, delivered through one entry. Every trigger (a job_ended
 * event, a reconnect whose status shows ends, the agent going idle) only pokes
 * the session; deliverPending reads the runtime's unacknowledged list (the one
 * source of truth), resumes the session's agent if it is not live (after a DSH
 * restart nobody has opened it yet), and compares it with the session log and
 * the agent's inbox:
 * - in the log: the model has it, so it is acknowledged (only then, so a notice
 *   lost before reaching the log is still listed by the runtime);
 * - queued by this host already: on its way. If a cancel clears the inbox, the
 *   next step's pre-step adds it back (queued()), so it reaches the next turn
 *   without waking the agent (the user just stopped the turn);
 * - never queued: an idle agent gets the batch queued and the last one as a
 *   followup, so one turn carries them all; a running agent gets them injected
 *   into its next step.
 */

import { jobNotice, jobNoticeId, jobNoticeMessage } from './job-notice.js'
import type { NoticeMessageLike } from './job-notice.js'
import type { JobEnded, JobId, RuntimeId } from './runtime-protocol.js'

/** Job ends arriving within this window open one turn together. */
const JOB_NOTICE_BATCH_MS = 100

export interface DeliveryAgentLike {
  readonly session: {
    readonly header: { readonly id: string }
    snapshotEvents(): readonly { readonly type: string, readonly data: { readonly id?: unknown } }[]
  }
  readonly status: 'idle' | 'running'
  followup(message: NoticeMessageLike): void
  inject(message: NoticeMessageLike): void
}

export interface JobEndsSource {
  pendingJobEnds(sessionId: string): Promise<{ runtimeId: RuntimeId, ended: JobEnded[] } | undefined>
  acknowledgeJobNotices(runtimeId: RuntimeId, jobIds: JobId[]): Promise<void>
}

export class JobNoticeDelivery {
  /** Job notices this host queued and the runtime has not had acknowledged, per session. */
  private readonly outstanding = new Map<string, Map<string, NoticeMessageLike>>()
  private readonly scheduled = new Set<string>()

  constructor(
    private readonly source: JobEndsSource,
    private readonly agentFor: (sessionId: string) => Promise<DeliveryAgentLike | undefined>,
  ) {}

  /** Notices queued for the session that the runtime has not had acknowledged. */
  queued(sessionId: string): NoticeMessageLike[] {
    return [...(this.outstanding.get(sessionId)?.values() ?? [])]
  }

  poke(sessionId: string): void {
    // Ends arriving within the window are delivered together.
    if (this.scheduled.has(sessionId)) return
    this.scheduled.add(sessionId)
    setTimeout(() => {
      this.scheduled.delete(sessionId)
      void this.deliverPending(sessionId).catch(() => undefined)
    }, JOB_NOTICE_BATCH_MS).unref()
  }

  private async deliverPending(sessionId: string): Promise<void> {
    const pending = await this.source.pendingJobEnds(sessionId)
    if (pending === undefined || pending.ended.length === 0) return
    const agent = await this.agentFor(sessionId)
    if (agent === undefined) return // stays unacknowledged; the next poke retries
    const logged = new Set(
      agent.session.snapshotEvents()
        .filter(event => event.type === 'user/message')
        .flatMap(event => typeof event.data.id === 'string' ? [event.data.id] : []),
    )
    let queued = this.outstanding.get(sessionId)
    if (queued === undefined) this.outstanding.set(sessionId, queued = new Map<string, NoticeMessageLike>())
    const seen = pending.ended.filter(ended => logged.has(jobNoticeId(ended.jobId))).map(ended => ended.jobId)
    const fresh = pending.ended.filter(ended => !logged.has(jobNoticeId(ended.jobId)) && !queued.has(jobNoticeId(ended.jobId)))
    const wake = agent.status === 'idle'
    // followup starts the new turn at once, so everything else is queued first.
    fresh.forEach((ended, index) => {
      const message = jobNoticeMessage(jobNotice(ended.jobId, ended.cause))
      queued.set(message.id, message)
      if (wake && index === fresh.length - 1) agent.followup(message)
      else agent.inject(message)
    })
    if (seen.length === 0) return
    await this.source.acknowledgeJobNotices(pending.runtimeId, seen)
    for (const jobId of seen) queued.delete(jobNoticeId(jobId))
  }
}
