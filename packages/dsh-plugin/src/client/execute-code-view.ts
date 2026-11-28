/**
 * Conversation row for `execute_code`: the code as highlighted Python, the
 * result as plain text, instead of the generic card's raw JSON arguments.
 * Registered on DSH's keyed `tool.call.toolview` slot under the tool name.
 *
 * A result with images (image_to_llm) is shown block by block: text as before,
 * each image as a thumbnail that opens the original. The image URL comes from
 * the loader DSH hands every tool row (the one its own image rows use), and
 * the original opens in DSH's ImageLightbox. DSH's `tool.call.images` slot is
 * not usable here: a slot has one declaring entry, and read_image's row is it.
 */

import { createElement, useEffect, useState } from 'react'
import { CodeBlock, ImageLightbox } from '@deepseek-ai/dsh-client-ui-primitives'

export const TOOL_NAME = 'execute_code'

interface ContentBlockLike {
  readonly type: string
  readonly text?: string
  /** DSH's durable image reference; handed to DSH's loader untouched. */
  readonly attachment?: AttachmentLike
}

/** The fields of DSH's image reference this row reads. */
interface AttachmentLike {
  readonly attachmentId?: string
  readonly name?: string
}

/** DSH's authorized image loader: a URL for one durable reference, with an optional cached answer. */
export type ImageLoader = ((attachment: AttachmentLike) => Promise<string>) & { peek?: (attachment: AttachmentLike) => string | undefined }

/** The fields of DSH's tool-call block this row reads (preparing, started, or settled). */
interface ToolCallBlockLike {
  readonly phase?: 'preparing' | 'start'
  readonly args?: unknown
  readonly argsRaw?: string
  readonly call?: { readonly argsRaw: string } | null
  readonly content?: readonly ContentBlockLike[]
  readonly isError?: boolean
  readonly error?: { readonly code: string }
}

export interface ExecuteCodeViewProps {
  readonly phase: 'preparing' | 'start' | 'result'
  readonly block: ToolCallBlockLike
  readonly useDisclosure: () => { readonly expanded: boolean, readonly toggle: () => void }
  /** Supplied by DSH to every tool row. */
  readonly loadImage?: ImageLoader
}

/** The `code` argument from the argument view, else from the raw JSON once complete. */
export function codeOf(block: ToolCallBlockLike): string {
  const args = block.args
  if (typeof args === 'object' && args !== null && typeof (args as { code?: unknown }).code === 'string') {
    return (args as { code: string }).code
  }
  const raw = block.argsRaw ?? block.call?.argsRaw
  if (raw === undefined) return ''
  try {
    const parsed: unknown = JSON.parse(raw)
    return typeof parsed === 'object' && parsed !== null && typeof (parsed as { code?: unknown }).code === 'string'
      ? (parsed as { code: string }).code
      : ''
  } catch {
    return ''
  }
}

/** The result text the model received; null until the call settles. */
export function outputOf(phase: ExecuteCodeViewProps['phase'], block: ToolCallBlockLike): string | null {
  if (phase !== 'result') return null
  return (block.content ?? []).flatMap(item => item.type === 'text' && typeof item.text === 'string' ? [item.text] : []).join('')
}

/** The settled result as runs of text and of images, in block order; empty text blocks are dropped. */
export function runsOf(block: ToolCallBlockLike): ({ text: string } | { images: AttachmentLike[] })[] {
  const runs: ({ text: string } | { images: AttachmentLike[] })[] = []
  for (const item of block.content ?? []) {
    if (item.type === 'image' && item.attachment !== undefined) {
      const last = runs.at(-1)
      if (last !== undefined && 'images' in last) last.images.push(item.attachment)
      else runs.push({ images: [item.attachment] })
    } else if (item.type === 'text' && typeof item.text === 'string' && item.text !== '') {
      runs.push({ text: item.text })
    }
  }
  return runs
}

function statusOf(phase: ExecuteCodeViewProps['phase'], block: ToolCallBlockLike): string {
  if (phase !== 'result') return 'Running'
  if (block.error?.code === 'interrupted') return 'Stopped'
  return block.isError === true ? 'Error' : ''
}

const monospace = 'var(--dsw-font-mono, ui-monospace, SFMono-Regular, Menlo, monospace)'

function textBlock(key: string, text: string): unknown {
  return createElement('pre', {
    key,
    style: {
      fontFamily: monospace, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-word',
      margin: '6px 0 0', padding: 8, borderRadius: 6, background: 'var(--shiki-background, rgba(127,127,127,0.08))',
    },
  }, text)
}

/** One image of the result: a height-limited thumbnail; a click opens the original. */
export function ImageThumbnail(props: { readonly attachment: AttachmentLike, readonly loadImage?: ImageLoader }): unknown {
  const { attachment, loadImage } = props
  const name = attachment.name ?? 'image'
  const [url, setUrl] = useState<string | null>(() => loadImage?.peek?.(attachment) ?? null)
  const [failed, setFailed] = useState(loadImage === undefined)
  const [open, setOpen] = useState(false)
  useEffect(() => {
    if (loadImage === undefined) return
    let live = true
    loadImage(attachment).then((loaded) => { if (live) setUrl(loaded) }, () => { if (live) setFailed(true) })
    return () => { live = false }
  }, [attachment.attachmentId, loadImage])
  if (url === null) {
    return createElement('span', { style: { fontSize: 12, opacity: 0.7 } }, failed ? `Could not load ${name}` : `Loading ${name}…`)
  }
  return createElement('span', null, [
    createElement('button', {
      key: 'thumbnail',
      type: 'button',
      title: name,
      'aria-label': `Open ${name}`,
      onClick: () => { setOpen(true) },
      style: { padding: 0, border: 'none', background: 'none', cursor: 'zoom-in', display: 'block' },
    }, createElement('img', { src: url, alt: name, style: { display: 'block', maxHeight: 160, maxWidth: '100%', borderRadius: 6 } })),
    open
      ? createElement(ImageLightbox, { key: 'original', src: url, alt: name, labels: { dialog: `Image ${name}`, close: 'Close' }, onClose: () => { setOpen(false) } })
      : null,
  ])
}

export function ExecuteCodeView(props: ExecuteCodeViewProps): unknown {
  const { phase, block } = props
  const { expanded, toggle } = props.useDisclosure()
  const code = codeOf(block)
  const output = outputOf(phase, block)
  const runs = output === null ? [] : runsOf(block)
  const firstLine = code.split('\n').find(line => line.trim() !== '') ?? ''
  const status = statusOf(phase, block)
  const header = createElement('button', {
    key: 'header',
    type: 'button',
    onClick: toggle,
    'aria-expanded': expanded,
    style: {
      // Same size and muted tone as DSH's other tool rows (13px / 24px).
      display: 'flex', gap: 6, alignItems: 'baseline', width: '100%', padding: 0,
      background: 'none', border: 'none', color: 'rgb(173, 178, 184)', cursor: 'pointer', textAlign: 'left',
      fontFamily: 'inherit', fontSize: 13, lineHeight: '24px',
    },
  }, [
    createElement('span', { key: 'chevron', 'aria-hidden': true }, expanded ? '⌄' : '›'),
    createElement('span', { key: 'name' }, `Tool call · ${TOOL_NAME}`),
    createElement('span', {
      key: 'first',
      style: { fontFamily: monospace, opacity: 0.7, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: '1 1 auto' },
    }, firstLine),
    status === '' ? null : createElement('span', { key: 'status', style: { opacity: 0.7 } }, status),
  ])
  if (!expanded) return createElement('div', null, header)
  return createElement('div', null, [
    header,
    createElement(CodeBlock, {
      key: 'code',
      code,
      lang: 'python',
      streaming: phase === 'preparing',
      copyLabel: 'Copy',
      copiedLabel: 'Copied',
    }),
    ...output === null
      ? []
      : !runs.some(run => 'images' in run)
          ? [textBlock('output', output === '' ? '(no output)' : output)]
          : runs.map((run, index) => 'text' in run
              ? textBlock(`output-${String(index)}`, run.text)
              : createElement('div', { key: `images-${String(index)}`, style: { display: 'flex', flexWrap: 'wrap', gap: 6, margin: '6px 0 0' } },
                  run.images.map((attachment, position) => createElement(ImageThumbnail, { key: String(position), attachment, loadImage: props.loadImage })))),
  ])
}
