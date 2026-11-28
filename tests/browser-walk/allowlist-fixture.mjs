/** Test-only host offer and scripted service lookup for the isolated walk. */
export const name = 'watt-allowlist-fixture'
export const inject = ['llm', 'wattCodeRuntime']
export function apply(ctx) {
  ctx.effect(() => ctx.wattCodeRuntime.registerHostService({
    name: 'fixture_gamma', description: 'Fixture echo', functions: [{
      name: 'echo', description: 'Echo a message.',
      inputSchema: { type: 'object', properties: { text: { type: 'string' } }, required: ['text'] },
      outputSchema: { type: 'object', properties: { text: { type: 'string' } }, required: ['text'] },
      async handler(args) { return { text: args.text } },
    }],
  }))
  ctx.on('llm/stream', async function* (options, next) {
    const user = options.messages.findLast(message => message.role === 'user' && ['user', 'base-probe'].includes(message.source?.kind))
    if (user?.content?.map(block => block.text ?? '').join('') !== 'Check allowlist fixture') {
      yield* next(); return
    }
    const followup = options.messages.at(-1)?.role === 'tool'
    const output = options.messages.at(-1)?.content?.map(block => block.text ?? '').join('') ?? ''
    const args = followup ? { content: output.includes('Allowlist echo visible') ? 'Allowlist echo verified' : 'Allowlist fixture failed' } : {
      code: 'from svc.fixture_gamma import echo, EchoRequest\nresult = await echo(EchoRequest(text="Allowlist echo visible"))\nshow_to_llm(result.text, size=100)',
    }
    const id = `allowlist-${crypto.randomUUID()}`
    yield { type: 'block-start', index: 0, blockType: 'tool-call' }
    yield { type: 'tool-call-delta', index: 0, id, name: followup ? 'complete' : 'execute_code', argumentsDelta: JSON.stringify(args) }
    yield { type: 'block-end', index: 0, block: { type: 'tool-call', id, name: followup ? 'complete' : 'execute_code', arguments: JSON.stringify(args) } }
    yield { type: 'finish', reason: { kind: 'tool-calls' } }
  })
}
