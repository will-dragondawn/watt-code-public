/**
 * A DSH plugin that offers the `probe` host service (host-services), the way
 * Chat Hall will: `inject: ['wattCodeRuntime']` and one registration for the
 * plugin's lifetime. Used by the browser walk and manual-e2e.md only; the
 * product does not know about it.
 *
 * echo(text) -> { text, session }: the text back, with the session the call
 *   came from (null for a runtime bound to no session).
 * fail(message) -> throws Error(message).
 */

export const name = 'watt-code-probe-host-service'
export const inject = ['wattCodeRuntime']

const functions = [
  {
    name: 'echo',
    description: 'Return the text, with the id of the session the call came from.',
    inputSchema: { type: 'object', properties: { text: { type: 'string' } }, required: ['text'] },
    outputSchema: { title: 'Echoed', type: 'object', properties: { text: { type: 'string' }, session: { type: ['string', 'null'] } }, required: ['text', 'session'] },
    async handler(args, context) {
      return { text: args.text, session: context.sessionId }
    },
  },
  {
    name: 'fail',
    description: 'Fail with the given message.',
    inputSchema: { type: 'object', properties: { message: { type: 'string' } }, required: ['message'] },
    outputSchema: { type: 'object', properties: {} },
    async handler(args) {
      throw new Error(args.message)
    },
  },
]

export function apply(ctx) {
  ctx.effect(() => ctx.wattCodeRuntime.registerHostService({
    name: 'probe',
    description: 'A probe host service for checking host services by hand: echo and fail.',
    functions,
  }))
}
