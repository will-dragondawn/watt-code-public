/**
 * runtime-quick-bind AC-3/AC-5 unit: the panel's batch binding, driven directly.
 * Each case stubs the list and the per-session bind so the outcome is read per
 * session id, and counts the binds that really ran.
 */

const PLUGIN = process.env.F15_PLUGIN_ROOT
const { pathToFileURL } = await import('node:url')
const { join } = await import('node:path')

const load = async name => import(pathToFileURL(join(PLUGIN, 'dist', 'client', name)).href)

/** One batch with a list and bind stub; returns the result lines and the binds that ran. */
async function run({ ids, rows, bindResults = [], listError = null }) {
  const { bindSessions } = await load('batch-bind.js')
  const bound = []
  const progress = []
  const outcome = await bindSessions({
    ids,
    outcome: {},
    list: async () => (listError === null ? { ok: true, value: rows } : { ok: false, code: listError.code, message: listError.message }),
    bind: async sessionId => {
      bound.push(sessionId)
      return bindResults[bound.length - 1] ?? { runtimeId: `rt1_${String(bound.length).padStart(8, '0')}-0000-4000-8000-000000000000` }
    },
    onProgress: results => progress.push({ ...results }),
  })
  return { outcome, bound, progress }
}

export async function skippedRow() {
  const { outcome, bound } = await run({
    ids: ['s1', 's2'],
    rows: [{ sessionId: 's1', current: null }, { sessionId: 's2', current: 'rt1_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa' }],
  })
  return { results: outcome.results, bound }
}

export async function cancelledBatch() {
  // Cancelling never calls the batch: nothing is read and nothing is bound.
  const { bindSessions } = await load('batch-bind.js')
  let calls = 0
  const outcome = await bindSessions({ ids: [], outcome: {}, list: async () => { calls += 1; return { ok: true, value: [] } }, bind: async () => { calls += 1; return {} } })
  return { calls, results: outcome.results }
}

export async function distinctIds() {
  const { outcome, bound } = await run({
    ids: ['s1', 's2'],
    rows: [{ sessionId: 's1', current: null }, { sessionId: 's2', current: null }],
    bindResults: [
      { runtimeId: 'rt1_11111111-1111-4111-8111-111111111111' },
      { runtimeId: 'rt1_22222222-2222-4222-8222-222222222222' },
    ],
  })
  return { results: outcome.results, bound }
}

export async function listFailureKeepsChecks() {
  const { outcome, bound } = await run({ ids: ['s1'], rows: [], listError: { code: 'BAD_REQUEST', message: 'the session list is unavailable' } })
  return { results: outcome.results, bound, listError: outcome.listError }
}

export async function onlyCheckedRowsGetResults() {
  const { bindSessions } = await load('batch-bind.js')
  const bound = []
  const outcome = await bindSessions({
    ids: ['s1'],
    // s2 is bound and not checked; s3 is unchecked and unbound.
    outcome: { s2: 'selected 22222222' },
    list: async () => ({ ok: true, value: [
      { sessionId: 's1', current: null },
      { sessionId: 's2', current: 'rt1_22222222-2222-4222-8222-222222222222' },
      { sessionId: 's3', current: null },
    ] }),
    bind: async sessionId => { bound.push(sessionId); return { runtimeId: 'rt1_11111111-1111-4111-8111-111111111111' } },
  })
  return { results: outcome.results, bound }
}

export async function failingRowDoesNotStopOthers() {
  const { outcome, bound } = await run({
    ids: ['s1', 's2', 's3'],
    rows: [{ sessionId: 's1', current: null }, { sessionId: 's2', current: null }, { sessionId: 's3', current: null }],
    bindResults: [
      { runtimeId: 'rt1_11111111-1111-4111-8111-111111111111' },
      { error: 'BAD_REQUEST: the session is read-only' },
      { runtimeId: 'rt1_33333333-3333-4333-8333-333333333333' },
    ],
  })
  return { results: outcome.results, bound }
}
