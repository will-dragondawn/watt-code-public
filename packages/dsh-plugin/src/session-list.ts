/**
 * The recovery list's data: the sessions a Watt Code runtime can be bound to,
 * each with the group it belongs to and the runtime it is bound to now.
 * Facts only — the panel sorts and preselects.
 */

import type { RuntimeId, SessionEntry, SessionGroup } from './runtime-protocol.js'

/** One row of DSH's visible session list, as far as this listing reads it. */
export interface SessionRowLike {
  readonly sessionId: string
  readonly cwd?: string
  /** Message time of the latest user message, epoch ms (DSH's list ordering fact). */
  readonly updatedAt: number
  readonly running: boolean
  /** A subagent's own session is not a conversation a person reopens. */
  readonly origin?: 'subagent'
  /** DSH's blankness: a session created but holding no turn yet. */
  readonly blank?: boolean
  /** DSH's projected values for the row; `title` is the session's name (null before one lands). */
  readonly projections?: {
    readonly values?: {
      readonly title?: string | null
      /** DSH's `sandboxMode` projection: absent until the session records a mode event. */
      readonly sandboxMode?: string | null
    }
  }
}

/** A session with a message this recent is offered checked when the panel opens. */
export const RECENT_MS = 24 * 60 * 60 * 1000

/** A DSH workspace: the fallback group of a session outside every repository. */
export interface WorkspaceLike {
  readonly id: string
  readonly title?: string
  readonly path?: string
  readonly sessionIds: readonly string[]
}

export interface SessionListFacts {
  /** DSH's visible session rows. */
  readonly rows: readonly SessionRowLike[]
  /** Sessions in DSH's archive; they are not offered. */
  readonly archived: readonly string[]
  readonly workspaces: readonly WorkspaceLike[]
  /** The session's current runtime, null when unbound. */
  readonly selectionOf: (sessionId: string) => RuntimeId | null
  readonly groupOf: (cwd: string | null, workspaceId: string | null, sessionId: string) => Promise<SessionGroup>
}

/** The last path segment, for a group that has no title of its own. */
function directoryName(path: string): string {
  const parts = path.split('/').filter(part => part !== '')
  return parts[parts.length - 1] ?? path
}

/** How a group is named in the panel: its workspace title, else the directory's name. */
export function groupTitleOf(group: SessionGroup, cwd: string | null, workspaceTitle: string | undefined, workspacePath: string | undefined): string {
  if (group.kind === 'git') return directoryName(group.commonDir.replace(/\/[^/]*$/, ''))
  if (workspaceTitle !== undefined && workspaceTitle !== '') return workspaceTitle
  if (workspacePath !== undefined && workspacePath !== '') return directoryName(workspacePath)
  return cwd === null ? group.workspaceId : directoryName(cwd)
}

/** The group two entries share, as one comparable string. */
export function groupKeyOf(group: SessionGroup): string {
  return group.kind === 'git' ? `git:${group.commonDir}` : `workspace:${group.workspaceId}`
}

/**
 * The bindable sessions in DSH's order: every visible session that is not
 * archived and not a subagent's own session. Every session of this profile is
 * a Watt Code session whatever preset it uses (invariant 7), so nothing here
 * reads a preset id.
 */
export async function buildSessionEntries(facts: SessionListFacts): Promise<SessionEntry[]> {
  const archived = new Set(facts.archived)
  const workspaceOf = new Map<string, string>()
  const workspaceById = new Map<string, WorkspaceLike>()
  for (const workspace of facts.workspaces) {
    workspaceById.set(workspace.id, workspace)
    for (const id of workspace.sessionIds) if (!workspaceOf.has(id)) workspaceOf.set(id, workspace.id)
  }
  const entries: SessionEntry[] = []
  for (const row of facts.rows) {
    // A blank session has no conversation to recover: it was created and never
    // used, so it has no name and nothing to return to.
    if (row.origin === 'subagent' || row.blank === true || archived.has(row.sessionId)) continue
    const cwd = row.cwd ?? null
    const workspaceId = workspaceOf.get(row.sessionId) ?? null
    const group = await facts.groupOf(cwd, workspaceId, row.sessionId)
    const workspace = workspaceId === null ? undefined : workspaceById.get(workspaceId)
    entries.push({
      sessionId: row.sessionId,
      title: row.projections?.values?.title ?? null,
      cwd,
      group,
      groupTitle: groupTitleOf(group, cwd, workspace?.title, workspace?.path),
      lastActivityAt: row.updatedAt,
      running: row.running,
      current: facts.selectionOf(row.sessionId),
      preselected: false,
    })
  }
  return entries
}

/**
 * The panel's order and its initial checks (R3): the current session's group
 * first, then each group by its newest message, rows newest first; checked are
 * the current group's unbound sessions with a message in the last 24 hours.
 * A session whose entry is missing has no current group, so nothing is checked.
 */
export function orderSessions(
  entries: readonly SessionEntry[],
  currentSessionId: string,
  now: number,
): SessionEntry[] {
  const newestOf = new Map<string, number>()
  for (const entry of entries) {
    const key = groupKeyOf(entry.group)
    newestOf.set(key, Math.max(newestOf.get(key) ?? 0, entry.lastActivityAt))
  }
  const current = entries.find(entry => entry.sessionId === currentSessionId)
  const currentGroup = current === undefined ? null : groupKeyOf(current.group)
  const ordered = [...entries].sort((left, right) => {
    const leftKey = groupKeyOf(left.group)
    const rightKey = groupKeyOf(right.group)
    if (leftKey !== rightKey) {
      if (leftKey === currentGroup) return -1
      if (rightKey === currentGroup) return 1
      const byNewest = (newestOf.get(rightKey) ?? 0) - (newestOf.get(leftKey) ?? 0)
      if (byNewest !== 0) return byNewest
      return leftKey < rightKey ? -1 : 1
    }
    return right.lastActivityAt - left.lastActivityAt
  })
  return ordered.map(entry => ({
    ...entry,
    preselected: currentGroup !== null
      && entry.current === null
      && groupKeyOf(entry.group) === currentGroup
      && now - entry.lastActivityAt <= RECENT_MS,
  }))
}
