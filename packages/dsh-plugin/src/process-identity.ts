/**
 * Host-side process identity checks through the fixed Python helper
 * (`identity.py` in this package), which reads the kernel's raw start time via
 * macOS libproc. A bare PID is never treated as identity.
 */

import { execFile } from 'node:child_process'
import type { ProcessIdentity } from './runtime-protocol.js'

export type IdentityLookup =
  | { kind: 'found', identity: ProcessIdentity }
  | { kind: 'gone' }
  | { kind: 'failed', message: string }

interface RawIdentity {
  pid?: unknown
  uid?: unknown
  startSec?: unknown
  startUsec?: unknown
  error?: unknown
}

function parseIdentity(raw: string, pid: number): ProcessIdentity {
  const value = JSON.parse(raw) as RawIdentity
  if (value.pid !== pid || typeof value.uid !== 'number' || typeof value.startUsec !== 'number'
    || typeof value.startSec !== 'string') {
    throw new Error('identity helper returned an unexpected shape')
  }
  return { pid, uid: value.uid, startSec: value.startSec, startUsec: value.startUsec }
}

/** Query one process identity; exit 3 means the process is gone. */
export function queryIdentity(python: string, scriptPath: string, pid: number): Promise<IdentityLookup> {
  return new Promise((resolve) => {
    execFile(
      python,
      [scriptPath, '--pid', String(pid)],
      { env: {}, timeout: 2000, maxBuffer: 64 * 1024 },
      (error, stdout, stderr) => {
        if (error === null) {
          try {
            resolve({ kind: 'found', identity: parseIdentity(stdout, pid) })
          } catch (parseError) {
            resolve({ kind: 'failed', message: parseError instanceof Error ? parseError.message : String(parseError) })
          }
          return
        }
        const code = (error as { code?: unknown }).code
        if (code === 3) {
          resolve({ kind: 'gone' })
          return
        }
        const detail = stderr.trim() === ''
          ? (typeof code === 'number' || typeof code === 'string' ? String(code) : error.message)
          : stderr.trim()
        resolve({ kind: 'failed', message: detail })
      },
    )
  })
}

/** Exact match of every recorded identity field. */
export function sameIdentity(left: ProcessIdentity, right: ProcessIdentity): boolean {
  return left.pid === right.pid
    && left.uid === right.uid
    && left.startSec === right.startSec
    && left.startUsec === right.startUsec
}

/**
 * Signal one process group only while the recorded identity still matches.
 * @returns true when the signal was sent (or the process was already gone).
 */
export async function killConfirmedGroup(
  python: string,
  scriptPath: string,
  identity: ProcessIdentity,
): Promise<boolean> {
  const lookup = await queryIdentity(python, scriptPath, identity.pid)
  if (lookup.kind === 'gone') return true
  if (lookup.kind === 'failed' || !sameIdentity(lookup.identity, identity)) return false
  try {
    process.kill(-identity.pid, 'SIGKILL')
    return true
  } catch {
    return false
  }
}
