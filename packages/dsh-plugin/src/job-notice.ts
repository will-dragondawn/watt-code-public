/**
 * Background job notices: one fixed-template message per ended job (invariant 1).
 * The session-log format is a one-way door: header, strict JSON, one of three
 * fixed Chinese sentences, nothing else; arbitrary text (output, exit code, command)
 * never enters it.
 */

import type { JobEndCause, JobId } from './runtime-protocol.js'
import { NOTICE_LIMIT_BYTES, ProtocolError, utf8Bytes } from './runtime-protocol.js'

export const JOB_NOTICE_HEADER = 'WATT_CODE_JOB_NOTICE_V1'
export const JOB_NOTICE_SOURCE_KIND = 'watt-code-job-notice-v1'

export type JobNoticeId = `jn1_${string}`

export interface JobNotice {
  v: 1
  id: JobNoticeId
  jobId: JobId
  cause: JobEndCause
}

/** One notice id per job: delivering the same end twice yields the same id. */
export function jobNoticeId(jobId: JobId): JobNoticeId {
  return `jn1_${jobId.slice('jb1_'.length)}`
}

export function jobNotice(jobId: JobId, cause: JobEndCause): JobNotice {
  return { v: 1, id: jobNoticeId(jobId), jobId, cause }
}

/** The fixed sentence for one notice; also its UI summary. */
export function jobNoticeText(notice: JobNotice): string {
  switch (notice.cause) {
    case 'stopped': return `Background job ${notice.jobId} was stopped by the user.`
    case 'timeout': return `Background job ${notice.jobId} timed out and was stopped.`
    case 'finished': return `Background job ${notice.jobId} has ended.`
  }
}

export function renderJobNotice(notice: JobNotice): string {
  const text = `${JOB_NOTICE_HEADER}\n${JSON.stringify(notice)}\n${jobNoticeText(notice)}`
  if (utf8Bytes(text) > NOTICE_LIMIT_BYTES) throw new ProtocolError('job notice exceeds its byte limit')
  return text
}

export interface NoticeMessageLike {
  id: string
  role: 'user'
  content: { type: 'text', text: string }[]
  source: { kind: string, form: 'notice', summary: string }
}

/** The session message DSH commits for one notice: shown as a notice row, not a user bubble. */
export function jobNoticeMessage(notice: JobNotice): NoticeMessageLike {
  return {
    id: notice.id,
    role: 'user',
    content: [{ type: 'text', text: renderJobNotice(notice) }],
    source: { kind: JOB_NOTICE_SOURCE_KIND, form: 'notice', summary: jobNoticeText(notice) },
  }
}
