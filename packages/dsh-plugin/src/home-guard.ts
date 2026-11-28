/**
 * Refuse to load while DSH_HOME resolves to the old (0.2.1) DSH home or an
 * alias of it. Both plugin entries share this guard.
 */

import { realpathSync } from 'node:fs'
import { homedir } from 'node:os'
import { resolve } from 'node:path'

function realOrResolved(path: string): string {
  try {
    return realpathSync(path)
  } catch {
    return resolve(path)
  }
}

export interface HomeGuardConfig {
  /** Absolute path of the old DSH home; loading from it (or an alias) is refused. */
  oldHome: string
}

export function assertNotOldHome(config: HomeGuardConfig): void {
  if (typeof config.oldHome !== 'string' || config.oldHome === '') {
    throw new Error('watt-code: config.oldHome must be the absolute path of the old DSH home')
  }
  const oldHome = realOrResolved(config.oldHome)
  // The target DSH falls back to ~/.dsh when DSH_HOME is unset; resolve the
  // same way instead of allowing the load just because the variable is empty.
  const configured = process.env.DSH_HOME
  const home = realOrResolved(configured === undefined || configured === '' ? resolve(homedir(), '.dsh') : configured)
  if (home === oldHome || home.startsWith(`${oldHome}/`)) {
    throw new Error(`watt-code: refusing to load while DSH_HOME resolves to the old DSH home ${oldHome}`)
  }
}
