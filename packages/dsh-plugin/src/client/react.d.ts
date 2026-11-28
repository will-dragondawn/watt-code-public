/** Minimal React surface used by this plugin's hand-written client bundle. */
declare module 'react' {
  export type ReactNode = unknown
  export function createElement(type: unknown, props?: Record<string, unknown> | null, ...children: unknown[]): ReactNode
  export function useState<T>(initial: T | (() => T)): [T, (next: T | ((previous: T) => T)) => void]
  export function useEffect(effect: () => void | (() => void), dependencies?: readonly unknown[]): void
  export function useRef<T>(initial: T): { current: T }
  export function useId(): string
}

declare module 'react-dom' {
  export function createPortal(children: unknown, container: unknown, key?: string): unknown
}

/** The page body the parameter popover portals into, and the focused element. */
declare const document: { body: unknown, activeElement: unknown }

/** Browser confirm; the DOM lib is not guaranteed by this package's type face. */
declare function confirm(message?: string): boolean

/** The DSH shared-table exports this bundle uses (baseline module, no `dsh.client.external`). */
declare module '@deepseek-ai/dsh-client-ui-primitives' {
  export function IconSettingsOutlineRegular(props: { size?: number; className?: string }): unknown
  export function useDismissOnOutsidePointer(
    root: { current: unknown },
    open: boolean,
    setOpen: (open: boolean) => void,
    portal?: { current: unknown },
  ): void
  export function MarkdownText(props: {
    text: string
    streaming?: boolean
    labels: { code: { copyLabel: string, copiedLabel: string }, footnotes: string }
  }): unknown
  export function ImageLightbox(props: {
    src: string
    alt: string
    labels: { dialog: string, close: string }
    onClose: () => void
  }): unknown
  export function CodeBlock(props: {
    code: string
    lang?: string
    streaming?: boolean
    copyLabel: string
    copiedLabel: string
  }): unknown
}
