/**
 * Tools the plugin brings to the runtime's PATH: today only `rg`, DSH's own
 * packaged ripgrep, wrapped so it always runs with `--no-config` as DSH runs
 * it (ambient configuration cannot enable a preprocessor). The directory goes
 * first on the runtime's PATH (invariant 2).
 */

import { chmod, mkdir, readFile, rename, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { resolveRgPath } from '@deepseek-ai/dsh-util-ripgrep'

function shellQuote(text: string): string {
  return `'${text.replaceAll("'", `'\\''`)}'`
}

/** The wrapper script for one rg executable. */
export function rgWrapper(rg: string): string {
  return `#!/bin/sh\nexec ${shellQuote(rg)} --no-config "$@"\n`
}

/**
 * Write (or refresh) `<binDir>/rg` and return binDir. The script is replaced
 * by a rename, so a runtime starting meanwhile never runs half a script.
 */
export async function prepareToolPath(binDir: string): Promise<string> {
  const script = rgWrapper(await resolveRgPath())
  const path = join(binDir, 'rg')
  const current = await readFile(path, 'utf8').catch(() => undefined)
  if (current === script) return binDir
  await mkdir(binDir, { recursive: true })
  const temporary = `${path}.${String(process.pid)}.tmp`
  await writeFile(temporary, script, { mode: 0o755 })
  await chmod(temporary, 0o755)
  await rename(temporary, path)
  return binDir
}
