// A literal session-log builder for the F5 swap unit tests: each call appends
// one event shaped like the target DSH's, and returns its seq.
export function log() {
  const events = []
  const push = (type, data, surfaceOp) => {
    const event = { type, seq: events.length, time: 0, data, ...(surfaceOp === undefined ? {} : { surfaceOp }) }
    events.push(event)
    return event.seq
  }
  const text = value => [{ type: 'text', text: value }]
  const api = {
    events,
    system: (value = 'SYS') => push('system/message', { turn: 1, step: 1, message: { role: 'system', content: text(value) } }, 'append'),
    systemReplace: (old, value) => push('system/message', { turn: 1, step: 1, message: { role: 'system', content: text(value) } }, { op: 'replace', startSeq: old, endSeq: old }),
    developer: () => push('developer/message', { turn: 1, step: 1, message: { role: 'developer', content: [] } }, 'append'),
    header: (model = 'm', tools = ['execute_code']) => push('request/header', { header: { config: { provider: 'p', model }, tools: tools.map(name => ({ name })) }, reason: 'series' }),
    context: contextWindow => push('request/context', { provider: 'p', model: 'm', ...(contextWindow === undefined ? {} : { contextWindow }) }),
    user: (value, kind = 'user') => push('user/message', { id: `u${events.length}`, role: 'user', content: text(value), source: { kind } }, 'append'),
    // input: the uncached input tokens; null for a reply without usage.
    assistant: (input, { calls = [], cacheRead, cacheWrite, interrupted = false } = {}) => push('assistant/message', {
      turn: 1,
      step: 1,
      message: { role: 'assistant', content: calls.map(id => ({ type: 'tool-call', id, name: 'execute_code', arguments: '{}' })) },
      stream: [],
      ...(input === null ? {} : { usage: { inputTokens: input, outputTokens: 1, ...(cacheRead === undefined ? {} : { cacheReadTokens: cacheRead }), ...(cacheWrite === undefined ? {} : { cacheWriteTokens: cacheWrite }) } }),
      ...(interrupted ? { interrupted: true } : {}),
    }, 'append'),
    result: id => push('tool/result', { turn: 1, step: 1, message: { role: 'tool', toolCallId: id, content: text('out') } }, 'append'),
    probe: record => push('plugin:watt-code/base-probe', record),
    prune: (seqs, tokens) => push('compaction/prune', { shadowedRange: { start: seqs[0], end: seqs.at(-1) }, shadowedSeqs: seqs, shadowedTokenCount: tokens }),
    placeholder: (seqs, kind = 'watt-code-swap') => push('user/message', { id: `s${events.length}`, role: 'user', content: text('[placeholder]'), source: { kind, form: 'notice', summary: '' } }, { op: 'replace', startSeq: seqs[0], endSeq: seqs.at(-1) }),
    /** One swap by this plugin: the prune directly followed by its placeholder. */
    swap: (seqs, tokens) => {
      api.prune(seqs, tokens)
      return api.placeholder(seqs)
    },
    /** One tool cycle: a reply with usage calling one tool, then its result. Returns both seqs. */
    cycle: (input, id) => [api.assistant(input, { calls: [id] }), api.result(id)],
    /** The model-visible node seqs, replayed from the log. */
    surface: () => {
      let nodes = []
      for (const event of events) {
        if (event.surfaceOp === undefined) continue
        if (event.surfaceOp === 'append') nodes.push(event.seq)
        else nodes = [...nodes.slice(0, nodes.indexOf(event.surfaceOp.startSeq)), event.seq, ...nodes.slice(nodes.indexOf(event.surfaceOp.endSeq) + 1)]
      }
      return nodes
    },
  }
  return api
}
