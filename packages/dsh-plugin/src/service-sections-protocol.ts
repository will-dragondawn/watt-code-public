/**
 * A session's own copy of service instructions: the data shared by the host
 * and the client. Browser-safe: no node imports.
 *
 * The copy is made when the session is created and changes only through the
 * session's Services box; what a service hands out later reaches the session
 * only when the user presses Update. Parsing lives in runtime-protocol.ts.
 */

import type { RegistrationId } from './runtime-protocol.js'

/** Plugin record type of the session's own copy of service instructions; the newest one wins (R7, R9, R11). */
export const SERVICE_SECTIONS_EVENT = 'plugin:watt-code/service-sections'

export interface SessionSection {
  id: string
  title: string
  text: string
  /** Always set: only sections with a global default order are copied (R7, R11). */
  order: number
  include: boolean
}

export interface SessionServiceCopy {
  registrationId: RegistrationId
  /** The service's name when copied; shown in the box and in the separator line. */
  name: string
  sections: SessionSection[]
}

/** v1; any other version is refused on restore (same path as R5). */
export interface ServiceSectionsRecord { v: 1, services: SessionServiceCopy[] }

/**
 * Reply of the three serviceSections methods: the session's copy, plus which registrations have instructions
 * now. The key is `copies`, not `services`: parseReply tells replies apart by their keys, and `services`
 * alone is the sessionServices reply (runtime-protocol.ts).
 */
export interface ServiceSectionsReply {
  copies: SessionServiceCopy[]
  /** Registration ids whose Update would change this session's copy: those rows are marked and show Update (R1, R4). */
  updatable: RegistrationId[]
}
