/**
 * Settling a cell's image items on the host, after the cell's result is back
 * and before the tool result goes to DSH.
 *
 * The runtime recorded only paths. Here the host asks whether the calling
 * model accepts images, judges the batch against the attachment store's
 * limits before reading anything, reads the files and hands them to the store
 * in one batch. An image that cannot be shown becomes a reason, never a throw;
 * an abort stops the work and is reported as null.
 *
 * The image files are only read, so invariant 5's link rules do not apply
 * (the runtime can read them anyway). Two rules stay: never wait on a FIFO,
 * and never read more than the size seen when the file was opened.
 */

import { constants } from 'node:fs'
import { open } from 'node:fs/promises'
import { basename, extname } from 'node:path'
import type { ImageAttachmentRef, SettledImage } from './finalize.js'
import { MODEL_REASON, READ_REASON, STORE_REASON, TYPE_REASON, UNKNOWN_REASON } from './finalize.js'
import type { CellResult } from './runtime-protocol.js'

/** One opened image file. */
export interface OpenImage {
  stat(): Promise<{ isFile: boolean, size: number }>
  /** Read up to `length` bytes at `position` into `buffer` at `offset`; 0 means the end of the file. */
  read(buffer: Uint8Array, offset: number, length: number, position: number): Promise<number>
  close(): Promise<void>
}

/** How image files are opened; tests count the calls. */
export interface ImageFiles {
  open(path: string): Promise<OpenImage>
}

const nodeFiles: ImageFiles = {
  async open(path) {
    // O_NONBLOCK: opening a FIFO returns at once instead of waiting for a writer.
    const file = await open(path, constants.O_RDONLY | constants.O_NONBLOCK)
    return {
      stat: async () => {
        const stat = await file.stat()
        return { isFile: stat.isFile(), size: stat.size }
      },
      read: async (buffer, offset, length, position) => (await file.read(buffer, offset, length, position)).bytesRead,
      close: () => file.close(),
    }
  },
}

interface ImageLimitsLike {
  readonly maxImageBytes: number
  readonly maxImagesPerMessage: number
  readonly maxMessageImageBytes: number
  readonly mediaTypes: readonly string[]
}

interface AttachmentsLike {
  readonly imageLimits: ImageLimitsLike
  saveImages(inputs: readonly { data: Uint8Array, mediaType: string, name: string }[]): Promise<readonly ImageAttachmentRef[]>
  isAttachmentError(error: unknown): error is Error & { code: string }
}

interface LlmLike {
  resolveModelInfo(provider: string, model: string, signal: AbortSignal): Promise<{ readonly inputModalities?: readonly string[] }>
}

export interface SettleContext {
  get(name: string): unknown
}

export interface SettleAgent {
  readonly session: { requestHeader(): { readonly config?: { readonly provider?: string, readonly model?: string } } | undefined }
  readonly options: { readonly provider?: string, readonly model?: string }
}

const MEDIA_TYPES: Readonly<Record<string, string>> = {
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.gif': 'image/gif',
}

/** Read the live abort state: it changes across an await, which the compiler's narrowing does not see. */
function aborted(signal: AbortSignal): boolean {
  return signal.aborted
}

interface Candidate {
  readonly index: number
  readonly path: string
  readonly mediaType: string
  file?: OpenImage
  size: number
  data?: Uint8Array
}

/**
 * Settle the image items of one cell result, in order; images[i] belongs to the i-th image item.
 * Without image items: returns [] and touches nothing. After every await: if signal.aborted, stop and
 * return null. Any other failure becomes a reason, never a throw.
 */
export async function settleImages(
  ctx: SettleContext,
  agent: SettleAgent,
  signal: AbortSignal,
  result: CellResult,
  files: ImageFiles = nodeFiles,
): Promise<SettledImage[] | null> {
  const paths = result.outputs.flatMap(item => 'image' in item ? [item.image] : [])
  if (paths.length === 0) return []
  const all = (reason: string): SettledImage[] => paths.map(() => ({ reason }))

  // 1. The model this call is actually using, resolved as cua's screenshot path does.
  const attachments = ctx.get('attachments') as AttachmentsLike | undefined
  const llm = ctx.get('llm') as LlmLike | undefined
  let provider: string | undefined
  let model: string | undefined
  try {
    const routed = agent.session.requestHeader()?.config
    provider = routed?.provider ?? agent.options.provider
    model = routed?.model ?? agent.options.model
  } catch {
    return all(UNKNOWN_REASON)
  }
  if (attachments === undefined || llm === undefined || provider === undefined || model === undefined) return all(UNKNOWN_REASON)
  let modalities: readonly string[] | undefined
  try {
    modalities = (await llm.resolveModelInfo(provider, model, signal)).inputModalities
  } catch {
    return aborted(signal) ? null : all(UNKNOWN_REASON)
  }
  if (aborted(signal)) return null
  if (modalities?.includes('image') !== true) return all(MODEL_REASON)

  // 2. Judge by the store's limits before reading; nothing is read for a refused batch.
  const limits = attachments.imageLimits
  const settled: SettledImage[] = all(READ_REASON)
  const candidates: Candidate[] = []
  paths.forEach((path, index) => {
    const mediaType = MEDIA_TYPES[extname(path).toLowerCase()]
    if (mediaType === undefined || !limits.mediaTypes.includes(mediaType)) settled[index] = { reason: TYPE_REASON }
    else candidates.push({ index, path, mediaType, size: 0 })
  })
  const refuse = (list: readonly Candidate[], reason: string): void => {
    for (const candidate of list) settled[candidate.index] = { reason }
  }
  // Counted before opening, so the host never holds more open files than one batch may carry.
  if (candidates.length > limits.maxImagesPerMessage) {
    refuse(candidates, 'TOO_MANY_IMAGES')
    return settled
  }
  const opened: Candidate[] = []
  const readAndStore = async (): Promise<SettledImage[] | null> => {
    const sized: Candidate[] = []
    for (const candidate of candidates) {
      try {
        candidate.file = await files.open(candidate.path)
        opened.push(candidate)
        const stat = await candidate.file.stat()
        if (aborted(signal)) return null
        if (!stat.isFile) continue
        candidate.size = stat.size
        if (stat.size > limits.maxImageBytes) settled[candidate.index] = { reason: 'IMAGE_TOO_LARGE' }
        else sized.push(candidate)
      } catch {
        if (aborted(signal)) return null
      }
    }
    if (sized.reduce((sum, candidate) => sum + candidate.size, 0) > limits.maxMessageImageBytes) {
      refuse(sized, 'IMAGES_TOO_LARGE')
      return settled
    }
    // Memory is taken only once the whole batch is known to fit.
    for (const candidate of sized) candidate.data = new Uint8Array(candidate.size)
    let readable = sized
    for (const candidate of readable) {
      const { file, data } = candidate
      if (file === undefined || data === undefined) continue
      try {
        // At most the size seen at open: a file that keeps growing does not keep the host reading.
        let got = 0
        while (got < data.length) {
          const count = await file.read(data, got, data.length - got, got)
          if (aborted(signal)) return null
          if (count <= 0) break
          got += count
        }
        // The file shrank after it was opened: it is not the image that was measured.
        if (got < data.length) delete candidate.data
      } catch {
        if (aborted(signal)) return null
        delete candidate.data
      }
    }
    readable = readable.filter(candidate => candidate.data !== undefined)
    if (readable.length === 0) return settled

    // 3. One batch: the store validates every image before it keeps any.
    try {
      const refs = await attachments.saveImages(readable.map(candidate => ({
        data: candidate.data as Uint8Array,
        mediaType: candidate.mediaType,
        name: basename(candidate.path),
      })))
      if (aborted(signal)) return null
      readable.forEach((candidate, position) => {
        const ref = refs[position]
        settled[candidate.index] = ref === undefined ? { reason: STORE_REASON } : { ref }
      })
    } catch (error) {
      if (aborted(signal)) return null
      refuse(readable, attachments.isAttachmentError(error) ? error.code : STORE_REASON)
    }
    return settled
  }
  let outcome: SettledImage[] | null
  try {
    outcome = await readAndStore()
  } finally {
    await Promise.all(opened.map(async (candidate) => { await candidate.file?.close().catch(() => undefined) }))
  }
  // Closing is awaited too: an abort that lands while the files close still wins.
  return aborted(signal) ? null : outcome
}
