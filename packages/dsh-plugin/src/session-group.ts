/**
 * Which conversations belong together in the recovery list: one Git repository
 * (its checkout root, any subdirectory of it, and every linked worktree) or,
 * where there is no repository, one DSH workspace.
 */

import { execFile } from 'node:child_process'
import type { SessionGroup } from './runtime-protocol.js'

/** How long one `git rev-parse` may take before the directory counts as no repository. */
export const GIT_QUERY_TIMEOUT_MS = 2000

/** The repository a directory belongs to as its absolute common dir; null when there is none. */
export type GitCommonDirQuery = (cwd: string) => Promise<string | null>

/**
 * Ask Git for the directory's common dir. A failure, a timeout or empty output
 * means "not inside a repository"; the directory is only read, never written.
 */
export const gitCommonDir: GitCommonDirQuery = cwd => new Promise(resolve => {
  execFile(
    'git',
    ['rev-parse', '--path-format=absolute', '--git-common-dir'],
    { cwd, timeout: GIT_QUERY_TIMEOUT_MS, killSignal: 'SIGKILL', encoding: 'utf8' },
    (error, stdout) => {
      const dir = typeof stdout === 'string' ? stdout.trim() : ''
      resolve(error === null && dir !== '' ? dir : null)
    },
  )
})

export interface Grouper {
  /**
   * The group of a session: its directory's repository, else its workspace.
   * A session with neither is a group of its own, so unrelated directories are
   * never merged into "no repository".
   */
  (cwd: string | null, workspaceId: string | null, sessionId: string): Promise<SessionGroup>
}

/** A directory path without its trailing separators; the root keeps its own. */
function stripTrailingSlashes(dir: string): string {
  return dir.length > 1 ? dir.replace(/[\\/]+$/, '') : dir
}

/**
 * A grouper that asks Git once per directory and remembers the answer for its
 * lifetime; one process-wide `git rev-parse` per directory, not per session.
 */
export function createGrouper(query: GitCommonDirQuery = gitCommonDir): Grouper {
  const byCwd = new Map<string, SessionGroup>()
  return async (cwd, workspaceId, sessionId) => {
    if (cwd === null) return { kind: 'workspace', workspaceId: workspaceId ?? `session:${sessionId}` }
    const known = byCwd.get(cwd)
    if (known !== undefined) return known
    const commonDir = await query(cwd)
    // One spelling per repository: `git rev-parse` may keep a trailing slash.
    const group: SessionGroup = commonDir === null
      ? { kind: 'workspace', workspaceId: workspaceId ?? `session:${sessionId}` }
      : { kind: 'git', commonDir: stripTrailingSlashes(commonDir) }
    byCwd.set(cwd, group)
    return group
  }
}
