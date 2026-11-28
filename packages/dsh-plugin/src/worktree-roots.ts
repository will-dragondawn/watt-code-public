/**
 * The extra writable directory a runtime needs to use git in a linked
 * worktree: the main repository's .git (runtime-permissions R7, R8; invariant 8).
 *
 * `<cwd>/.git` is writable by model code, so it is read like any file the
 * runtime controls: never through git, never following a symlink, never
 * waiting on a FIFO, only a regular file with one name. Only the fixed
 * structure git writes for a linked worktree, with a checked back-pointer, is
 * accepted; anything else grants nothing.
 */

import { constants, lstatSync, realpathSync } from 'node:fs'
import { basename, dirname, isAbsolute, join, sep } from 'node:path'
import { openPlainFile } from './host-file.js'

const MAX_POINTER_BYTES = 4096

/** The content of a small plain file, or undefined when it is not one. */
async function readPointer(path: string): Promise<string | undefined> {
  const file = await openPlainFile(path, constants.O_RDONLY)
  try {
    const buffer = Buffer.alloc(MAX_POINTER_BYTES + 1)
    const { bytesRead } = await file.read(buffer, 0, buffer.length, 0)
    if (bytesRead > MAX_POINTER_BYTES) return undefined
    return buffer.subarray(0, bytesRead).toString('utf8')
  } finally {
    await file.close()
  }
}

function within(path: string, root: string): boolean {
  return path === root || path.startsWith(root.endsWith(sep) ? root : root + sep)
}

function realOrSelf(path: string): string {
  try {
    return realpathSync.native(path)
  } catch {
    return path
  }
}

function isPlainDirectory(path: string): boolean {
  try {
    return lstatSync(path).isDirectory() && realpathSync.native(path) === path
  } catch {
    return false
  }
}

/**
 * The main repository's .git for a linked git worktree at cwd, or [] when cwd is not one.
 * Reads files only and never runs git: cwd is writable by model code.
 */
export async function worktreeGitRoots(cwd: string, alreadyWritable: readonly string[]): Promise<string[]> {
  try {
    const dotGit = join(cwd, '.git')
    const content = await readPointer(dotGit)
    const match = content === undefined ? null : /^gitdir: ([^\n]+)\n?$/.exec(content)
    if (match === null) return []
    const gitDir = match[1] ?? ''
    if (!isAbsolute(gitDir) || realpathSync.native(gitDir) !== gitDir) return []
    if (basename(dirname(gitDir)) !== 'worktrees') return []
    if (alreadyWritable.some(root => within(gitDir, realOrSelf(root)))) return []
    const back = await readPointer(join(gitDir, 'gitdir'))
    if (back === undefined || back.replace(/\n$/, '') !== dotGit) return []
    // The whole common dir, hooks and config included (owner 2026-11-24): DSH's rules
    // cannot keep a subdirectory of a writable root closed.
    return [dirname(dirname(gitDir))].filter(isPlainDirectory)
  } catch {
    return []
  }
}
