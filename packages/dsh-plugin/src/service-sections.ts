/**
 * A session's own copy of service instructions, on the host: made when the
 * session is created, changed from the session's Services box, replaced per
 * service by Update. Every change is a new record in the session log; the
 * newest one is the copy. What a service hands out later does not reach a
 * session until Update is pressed there.
 */

import { ManagerError } from './runtime-manager.js'
import type { RecordedSlot } from './prompt-slots-protocol.js'
import type { SlotSessionLike } from './prompt-slots.js'
import { checkSequence, sequenceMessage } from './prompt-sequence.js'
import type { RegistrationId, ServiceRecord } from './runtime-protocol.js'
import { parseServiceSectionsRecord } from './runtime-protocol.js'
import type { ServiceSectionsRecord, ServiceSectionsReply, SessionSection, SessionServiceCopy } from './service-sections-protocol.js'
import { SERVICE_SECTIONS_EVENT } from './service-sections-protocol.js'

/** A service's sections as a session copies them now: the ones with a default order, each with its defaults. */
function freshSections(service: ServiceRecord): SessionSection[] {
  const offered = service.instructions !== null && 'sections' in service.instructions ? service.instructions.sections : []
  return offered.flatMap((section) => {
    const preset = Object.hasOwn(service.sectionDefaults, section.id) ? service.sectionDefaults[section.id] : undefined
    return preset === undefined || preset.order === null ? [] : [{ ...section, order: preset.order, include: preset.include }]
  })
}

function hasInstructions(service: ServiceRecord): boolean {
  return service.instructions !== null && 'sections' in service.instructions
}

/**
 * What Update would make of this session's copies for one service (R11), without writing it:
 * kept sections keep this session's order and include, new ones take the defaults, removed
 * ones go; an older copy under the same name goes too.
 */
function updatedCopies(copies: SessionServiceCopy[], service: ServiceRecord): SessionServiceCopy[] {
  const mine = copies.find(copy => copy.registrationId === service.registrationId)
  const offered = service.instructions !== null && 'sections' in service.instructions ? service.instructions.sections : []
  const fresh = freshSections(service)
  const sections = offered.flatMap((section): SessionSection[] => {
    const kept = mine?.sections.find(item => item.id === section.id)
    if (kept !== undefined) return [{ ...section, order: kept.order, include: kept.include }]
    return fresh.filter(item => item.id === section.id)
  })
  const updated: SessionServiceCopy = { registrationId: service.registrationId, name: service.name, sections }
  if (mine !== undefined) return copies.flatMap(copy => copy.registrationId === service.registrationId ? [updated] : copy.name === service.name ? [] : [copy])
  return [...copies.filter(copy => copy.name !== service.name), updated]
}

/**
 * Whether Update would leave this session's copies as they are (R1): a copy that holds no section
 * counts as absent, copies are matched by registration id and sections by id, so a different
 * order of either is not a difference.
 */
function sameCopies(left: SessionServiceCopy[], right: SessionServiceCopy[]): boolean {
  const held = (copies: SessionServiceCopy[]) => copies.filter(copy => copy.sections.length > 0)
  const mine = held(left)
  const theirs = held(right)
  if (mine.length !== theirs.length) return false
  return mine.every((copy) => {
    const other = theirs.find(item => item.registrationId === copy.registrationId)
    if (other === undefined || other.name !== copy.name || other.sections.length !== copy.sections.length) return false
    return copy.sections.every((section) => {
      const match = other.sections.find(item => item.id === section.id)
      return match !== undefined && match.title === section.title && match.text === section.text && match.order === section.order && match.include === section.include
    })
  })
}

export class ServiceSections {
  constructor(
    private readonly write: (session: SlotSessionLike, record: ServiceSectionsRecord) => void,
    private readonly services: () => ServiceRecord[],
  ) {}

  /** The session's copy: its newest record. Throws when that record cannot be used. */
  copiesOf(session: SlotSessionLike): SessionServiceCopy[] {
    const event = [...session.snapshotEvents()].reverse().find(item => item.type === SERVICE_SECTIONS_EVENT)
    return event === undefined ? [] : parseServiceSectionsRecord(event.data).services
  }

  /**
   * A new session copies every registered service's sections with their
   * defaults, whatever their total size: over the limit, every step reports
   * it and the box brings it under (save). A session whose log already holds a copy or a sent system
   * prompt (a fork, a resume, a session from before this record existed)
   * keeps what its log says.
   */
  copyForNewSession(session: SlotSessionLike): void {
    if (session.snapshotEvents().some(event => event.type === SERVICE_SECTIONS_EVENT || event.type === 'system/message')) return
    const services = this.services().flatMap((service) => {
      const sections = freshSections(service)
      return sections.length === 0 ? [] : [{ registrationId: service.registrationId, name: service.name, sections }]
    })
    this.write(session, { v: 1, services })
  }

  get(session: SlotSessionLike): ServiceSectionsReply {
    return this.reply(this.readable(session))
  }

  /** Change one section's order and include for this session. */
  set(session: SlotSessionLike, slots: readonly RecordedSlot[], registrationId: RegistrationId, sectionId: string, order: number, include: boolean): ServiceSectionsReply {
    const copies = this.readable(session)
    if (!copies.some(copy => copy.registrationId === registrationId && copy.sections.some(section => section.id === sectionId))) {
      throw new ManagerError('BAD_REQUEST', 'this session has no such service section')
    }
    return this.save(session, slots, copies, copies.map(copy => copy.registrationId !== registrationId ? copy : {
      ...copy,
      sections: copy.sections.map(section => section.id === sectionId ? { ...section, order, include } : section),
    }))
  }

  /**
   * Replace the session's copy of one service with what the service hands out
   * now (R11).
   */
  update(session: SlotSessionLike, slots: readonly RecordedSlot[], registrationId: RegistrationId): ServiceSectionsReply {
    const service = this.services().find(item => item.registrationId === registrationId)
    if (service === undefined || !hasInstructions(service)) throw new ManagerError('BAD_REQUEST', 'this service has no instructions to update from')
    const copies = this.readable(session)
    return this.save(session, slots, copies, updatedCopies(copies, service))
  }

  private readable(session: SlotSessionLike): SessionServiceCopy[] {
    try {
      return this.copiesOf(session)
    } catch (error) {
      throw new ManagerError('BAD_REQUEST', error instanceof Error ? error.message : 'the service sections record cannot be read')
    }
  }

  /**
   * Every write checks the session's whole sequence first (R1, R12); a refused one changes nothing.
   * A copy already over the size limit (a new session's defaults can be: copyForNewSession) may be
   * written smaller while still over it, so it can be brought under one section at a time; until it
   * is under, no step uses it (PromptSlots.evaluate).
   */
  private save(session: SlotSessionLike, slots: readonly RecordedSlot[], current: SessionServiceCopy[], copies: SessionServiceCopy[]): ServiceSectionsReply {
    const problem = checkSequence(slots, copies)
    if (problem !== null) {
      const before = checkSequence(slots, current)
      if (!(problem.kind === 'too-large' && before?.kind === 'too-large' && problem.total < before.total)) throw new ManagerError('BAD_REQUEST', sequenceMessage(problem))
    }
    this.write(session, { v: 1, services: copies })
    return this.reply(copies)
  }

  private reply(copies: SessionServiceCopy[]): ServiceSectionsReply {
    // R1: only a service whose Update would change this session's copy is marked and shows Update.
    const updatable = this.services()
      .filter(service => hasInstructions(service) && !sameCopies(updatedCopies(copies, service), copies))
      .map(service => service.registrationId)
    return { copies, updatable }
  }
}
