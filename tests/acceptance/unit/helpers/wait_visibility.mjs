import assert from 'node:assert/strict'
import { waitDefinition as def } from '../../../../packages/dsh-plugin/dist/wait-definition.js'
import { watchComposerJobs } from '../../../../packages/dsh-plugin/dist/client/composer-jobs-state.js'

function intent() {
  const call = { type: 'tool/call', seq: 1, data: { callId: 'c', name: 'wait', arguments: '{"waiting_for":"exact reason"}' } }
  const result = { type: 'tool/result', surfaceOp: 'append', seq: 2, data: { message: { source: { callId: 'c' } } } }
  const ctx = { id: 'c', key: 'wait:c', start: { event: call, location: {} } }
  assert.deepEqual(def.match(call), { id: 'c', role: 'start' })
  const state = def.start(ctx, { event: call })
  assert.equal(def.buildViewNode({ ...ctx, state }), null)
  for (const reply of ['exact reason', 'No background job is running']) {
    const event = { ...result, data: { message: { ...result.data.message, content: [{ type: 'text', text: reply }] } } }
    assert.deepEqual(def.match(event), { id: 'c', role: 'update' })
    const settled = def.update({ ...ctx, state }, { event })
    assert.equal(def.buildViewNode({ ...ctx, state: settled }).data.reason, 'exact reason')
  }
  const denied = { ...result, data: { ...result.data, error: { name: 'AutoReviewDeniedError', code: 'AUTO_REVIEW_DENIED' } } }
  assert.equal(def.buildViewNode({ ...ctx, state: def.update({ ...ctx, state }, { event: denied }) }), null)
  assert.equal(def.buildViewNode({ id: 'c', key: 'wait:c' }), null)
  for (const args of ['{', '{}', '{"waiting_for":17}']) {
    assert.equal(def.match({ ...call, data: { ...call.data, arguments: args } }), null)
  }
}

const tick = () => new Promise(resolve => setImmediate(resolve))
function stream() {
  let send
  return {
    push: value => send({ value, done: false }),
    end: () => send({ done: true }),
    open(signal) {
      return { [Symbol.asyncIterator]() {
        return { next: () => new Promise(resolve => {
          send = resolve
          signal.addEventListener('abort', () => resolve({ done: true }), { once: true })
        }) }
      } }
    },
  }
}
async function jobs() {
  const selection = stream(), events = stream(), requests = [], stops = []
  let latest
  const watcher = watchComposerJobs({
    sessionId: 's', selection: signal => selection.open(signal), jobs: signal => events.open(signal),
    list: () => new Promise(resolve => requests.push(resolve)),
    stop: async (...args) => { stops.push(args); throw new Error('stop failed') },
    publish: snapshot => { latest = snapshot },
  })
  const choose = id => selection.push({ sessionId: 's', current: id })
  const a = { id: 'a', sessionId: 's', state: 'in-use', availability: 'idle', jobs: [{ id: 'j' }] }
  const b = { ...a, id: 'b' }
  try {
    choose('a'); events.push({}); await tick()
    requests.shift()([a]); await tick()
    const old = latest
    assert.equal(old.runtimeId, 'a')
    await assert.rejects(watcher.stop(old, 'j'), /stop failed/)
    assert.deepEqual(stops, [['a', 'j']])
    choose('b'); await tick()
    assert.equal(latest, null)
    await watcher.stop(old, 'j')
    assert.equal(stops.length, 1)
    const delayedA = requests.shift()
    requests.shift()([b]); await tick()
    delayedA([a]); await tick()
    assert.equal(latest.runtimeId, 'b')
    events.push({}); await tick()
    for (let i = 0; i < 6; i += 1) {
      events.push({}); events.push({}); await tick()
      assert.equal(requests.length, 1, 'global notices coalesce during the read')
      requests.shift()([{ ...b, jobs: [] }]); await tick()
      assert.deepEqual(latest.jobs, [], 'empty snapshot publishes under continuous global notices')
    }
    requests.shift()([{ ...b, availability: 'unreachable' }]); await tick()
    assert.equal(latest, null)
    events.push({}); await tick()
    const disconnected = requests.shift()
    events.end(); await tick()
    disconnected([b]); await tick()
    assert.equal(latest, null)
    await new Promise(resolve => setTimeout(resolve, 1100))
    choose('b'); events.push({}); await tick()
    requests.shift()([b]); await tick()
    assert.equal(latest.runtimeId, 'b')
  } finally { watcher.close() }
}

async function stopOne() {
  const selection = stream(), events = stream(), stops = []
  let rows, latest, finish
  const a = { id: 'a', kind: 'command' }
  const b = { id: 'b', kind: 'call', cancelling: true }
  const row = { id: 'r', sessionId: 's', state: 'in-use', availability: 'idle', jobs: [a, b] }
  rows = [row]
  const watcher = watchComposerJobs({
    sessionId: 's', selection: signal => selection.open(signal), jobs: signal => events.open(signal),
    list: async () => rows,
    stop: (...args) => { stops.push(args); return new Promise(resolve => { finish = resolve }) },
    publish: value => { latest = value },
  })
  try {
    selection.push({ sessionId: 's', current: 'r' }); events.push({}); await tick()
    const original = latest
    const stopping = watcher.stop(original, 'a')
    await watcher.stop(original, 'a')
    await watcher.stop(original, 'b')
    assert.deepEqual(stops, [['r', 'a']])
    assert.deepEqual(latest.jobs, [a, b], 'an outstanding stop is not a confirmed removal')
    rows = [{ ...row, jobs: [b] }]
    finish(); await stopping; await tick()
    assert.deepEqual(latest.jobs, [b], 'the other job stays visible')
  } finally { watcher.close() }
}

async function retryReads() {
  const selection = stream(), events = stream(), requests = []
  let latest
  const row = { id: 'r', sessionId: 's', state: 'in-use', availability: 'idle', jobs: [{ id: 'j', kind: 'call', cancelling: true }] }
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))
  const watcher = watchComposerJobs({
    sessionId: 's', selection: signal => selection.open(signal), jobs: signal => events.open(signal),
    list: () => new Promise((resolve, reject) => requests.push({ resolve, reject })),
    stop: async () => {}, publish: next => { latest = next },
  })
  try {
    selection.push({ sessionId: 's', current: 'r' }); events.push({}); await tick()
    requests.shift().resolve([row]); await tick()
    await sleep(1100)
    const slow = requests.shift()
    await sleep(1100)
    assert.equal(requests.length, 0, 'polling does not supersede a slow read')
    slow.resolve([{ ...row, jobs: [] }]); await tick()
    assert.deepEqual(latest.jobs, [])
    events.push({}); await tick()
    requests.shift().reject(new Error('transport unavailable')); await tick()
    assert.equal(latest, null)
    await sleep(1100)
    requests.shift().resolve([{ ...row, availability: 'unreachable' }]); await tick()
    assert.equal(latest, null)
    await sleep(1100)
    requests.shift().resolve([row]); await tick()
    assert.equal(latest.jobs[0].id, 'j', 'recovered without a new jobs or selection event')
  } finally { watcher.close() }
}

await ({ intent, jobs, stopOne, retryReads }[process.argv[2]])()
