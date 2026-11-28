/**
 * Opening a file the host owns inside a runtime's directory.
 *
 * The runtime's code can write in that directory, and the host is not held by
 * the runtime's write rules. A name the host is about to open may therefore be
 * a symlink or a hard link to a file elsewhere, a FIFO or a directory. The
 * host opens such a name only through this function: it never follows a
 * symlink, never waits on a FIFO, and refuses anything that is not a regular
 * file with exactly one name.
 */

import { constants } from 'node:fs'
import type { FileHandle } from 'node:fs/promises'
import { open } from 'node:fs/promises'

export async function openPlainFile(path: string, flags: number, mode?: number): Promise<FileHandle> {
  const file = await open(path, flags | constants.O_NOFOLLOW | constants.O_NONBLOCK, mode)
  try {
    const stat = await file.stat()
    if (!stat.isFile() || stat.nlink !== 1) throw new Error(`${path} is not a regular file with one name`)
  } catch (error) {
    await file.close()
    throw error
  }
  return file
}
