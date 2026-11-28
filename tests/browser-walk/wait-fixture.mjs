/** Test-only model script. Loaded via a local DSH profile patch, never in production. */
export const name = 'watt-wait-fixture'
export const inject = ['llm']

export function apply(ctx) {
  ctx.on('tools/pre-execute', async (exec, next) => {
    if (exec.name === 'wait' && exec.arguments?.waiting_for === 'Fixture review denial') {
      return {
        kind: 'deny', reason: 'Fixture blocked the wait',
        info: { name: 'AutoReviewDeniedError', code: 'AUTO_REVIEW_DENIED' },
      }
    }
    return next()
  })
  ctx.on('llm/stream', async function* (options, next) {
    const messages = options.messages
    const user = messages.findLast(message => message.role === 'user' && ['user', 'base-probe'].includes(message.source?.kind))
    const prompt = user?.content?.map(block => block.text ?? '').join('') ?? ''
    const command = /^WV (reject|wait|complete|give_up|many|missing|denied)$/.exec(prompt)?.[1]
    const baseProbe = prompt === 'Reply with the single token ACK and nothing else.'
    if (!command && !baseProbe) {
      const found = messages.findLast(m => m.role === 'user' && m.content?.some(b => /^WV /.test(b.text ?? '')))
      if (found) throw new Error(`Fixture did not select WV prompt: ${JSON.stringify(found.source)}`)
      yield* next(); return
    }
    const last = messages.at(-1)
    const afterTool = last?.role === 'tool'
    let tool, args
    if (baseProbe) {
      yield { type: 'block-start', index: 0, blockType: 'text' }
      yield { type: 'text-delta', index: 0, text: 'ACK' }
      yield { type: 'block-end', index: 0, block: { type: 'text', text: 'ACK' } }
      yield { type: 'finish', reason: { kind: 'stop' } }
      return
    }
    if (!afterTool && ['wait', 'many'].includes(command)) {
      tool = 'execute_code'
      args = { code: command === 'many'
        ? 'for i in range(6): sh_bg("sleep 180", purpose=f"Fixture worker {i+1}")'
        : 'sh_bg("sleep 180", purpose="Alpha worker")\nsh_bg("sleep 180", purpose="Beta worker")' }
    } else if (!afterTool && ['missing', 'denied'].includes(command)) {
      tool = 'wait'; args = command === 'missing' ? {} : { waiting_for: 'Fixture review denial' }
    } else if ((!afterTool && command === 'reject') || command === 'wait' && afterTool && last.content?.every(b => b.text === '')) {
      tool = 'wait'; args = { waiting_for: 'The fixture workers to finish' }
    } else if (!afterTool && command === 'give_up') {
      tool = 'give_up'; args = { preamble: 'Fixture give-up' }
    } else {
      tool = 'complete'; args = { content: `Fixture ${command} complete` }
    }
    const id = `wv-${crypto.randomUUID()}`
    const raw = JSON.stringify(args)
    yield { type: 'block-start', index: 0, blockType: 'tool-call' }
    yield { type: 'tool-call-delta', index: 0, id, name: tool, argumentsDelta: raw }
    yield { type: 'block-end', index: 0, block: { type: 'tool-call', id, name: tool, arguments: raw } }
    yield { type: 'usage', usage: { inputTokens: 10, outputTokens: 5 } }
    yield { type: 'finish', reason: { kind: 'tool-calls' } }
  })
}
