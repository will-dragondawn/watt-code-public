/**
 * "Single execution entry" agent preset plugin.
 *
 * The model sees exactly execute_code, complete and give_up. execute_code runs
 * Python in the session's persistent runtime (owned by the global runtime
 * host), and its result reaches the model only through finalizeContent. An
 * ordinary assistant message does not finish the turn: agent/turn-stopping
 * steers the model to continue. The complete and give_up tool results conclude
 * the turn.
 *
 * This module imports only node builtins, the shared protocol modules, and the
 * runtime host's service type, so the built artifact loads from the project
 * tree in the target DSH without a local node_modules copy of the harness.
 */

import { randomUUID } from 'node:crypto'
import type { ContentBlockLike } from './finalize.js'
import { capPlainText, finalizeContent, rememberExecution, rememberImages, rememberResultLimit } from './finalize.js'
import { contextLine, contextLineOf, rememberContextLine } from './context-line.js'
import type { SessionEventLike as LedgerEventLike } from './swap-ledger.js'
import type { SettleAgent, SettleContext } from './image-settle.js'
import { settleImages } from './image-settle.js'
import { assertNotOldHome } from './home-guard.js'
import type { CellResult, Notice } from './runtime-protocol.js'
import type { RuntimeService } from './runtime-service.js'
import { noticeMessage } from './runtime-notice.js'
import { FINAL_META_KEY } from './final-message.js'
import type { UserMessageLike } from './runtime-notice.js'
import type { AgentLike as ProbeAgentLike } from './swap-base-probe.js'
import { ensureBaseProbe } from './swap-base-probe.js'
import type { SessionLike as SwapSessionLike } from './swap.js'
import { swapBeforeStep } from './swap.js'
import type { SlotInput } from './prompt-slots-protocol.js'
import { parseSlotInputs } from './prompt-slots-protocol.js'
import { lastSystemText } from './prompt-slots.js'

export const STEER_TEXT = 'Continue using execute_code, or finish with complete or give_up.'
export const STEER_SOURCE_KIND = 'watt-code-steer'
export const WAIT_DESCRIPTION = 'End this turn while background jobs started with sh_bg() or svc_bg() are still running; you will be woken with a notice when one ends. Rejected when no background job is running. Use it only when nothing else in the task can proceed without those jobs.'
export const WAIT_PARAMETER = 'What you are waiting for, in one short user-facing sentence.'
export const WAIT_REJECTED = 'No background job is running; continue the task or finish with complete or give_up.'
export const STEER_SUMMARY = 'Continue or finish'

export const SYSTEM_PROMPT = `# COMMAND CENTER
\`execute_code\` runs Python in a persistent runtime: variables, imports and functions stay defined across calls. Assign what you will need again (a path, a command result, a helper) once and reuse it.

Nothing your code prints reaches you: print, help(), stdout, stderr, logging and the value of the last expression are all discarded. The only way to see a value is
show_to_llm(value, size=<bytes>)
\`size\` is required: the UTF-8 byte ceiling for this one message. Choose it for what you need to read: a count ~10, a paragraph a few hundred, a code section about its length.
To read documentation, use import inspect; show_to_llm(inspect.getdoc(obj), size=<bytes>) instead of help().
Show what your next decision needs (e.g. a count, the matching lines, the error message), not whole files or full logs. Show each value once, not inside a loop.

Top-level \`await\` works. For concurrency use asyncio and await every task before the code ends; pending tasks are cancelled. To let a service call keep running after the cell ends, hand it to svc_bg. Do not use threads: show_to_llm from another thread is dropped.

# FUNCTIONS
Predefined in the runtime. Relative paths and \`cwd\` start at the project root, so do not write the project's absolute path or \`cd\` into it.

sh(command: str, *, cwd: str | os.PathLike[str] | None = None, timeout: float | None = 120) -> subprocess.CompletedProcess[str]
Run one command with a fresh \`bash -c\`: pipes, \`&&\` and redirects work; shell state does not carry over to the next call. A nonzero exit code is returned, not raised. On timeout (seconds; None for no limit) subprocess.TimeoutExpired is raised. stdin is empty.
    r = sh(r'''rg -n 'def parse' src | head -20''')
    show_to_llm(r.stdout, size=1500)

sh_bg(command: str, *, purpose: str, cwd: str | os.PathLike[str] | None = None, timeout: float | None = None) -> Job
Start a command in the background with a fresh \`bash -c\` and return at once. \`purpose\` is one short sentence shown to the user. Without \`timeout\` it runs until it ends; with \`timeout\` (seconds) a job still running then is killed: the notice says it timed out and job.stdout holds only what was written before; job.returncode is negative unless the command caught SIGTERM and exited on its own.
    job.returncode            None while it runs, then the exit code
    job.stdout, job.stderr    the output so far, as str (not streams)
    job.kill()                end it and everything it started
    jobs() -> list            the running jobs: Job objects from sh_bg and call objects from svc_bg
    job = sh_bg(r'''make test 2>&1''', purpose="run the test suite")
    show_to_llm(job.stdout[-2000:], size=2000)

read_file(path: str | os.PathLike[str], *, offset: int = 1, limit: int = 2000) -> str
Lines \`offset\` to \`offset + limit - 1\` of a UTF-8 text file, each as "N: text", after a first line "<path>: lines a-b of N". Use it instead of cat, sed, head or tail. To see less, lower \`limit\`, not \`size\`. If show_to_llm cut the text, continue from the last line number you can see.
    show_to_llm(read_file("src/app.py", offset=120, limit=60), size=4000)

write_file(path: str | os.PathLike[str], content: str) -> None
Create or fully replace a UTF-8 text file, creating parent directories.

edit_file(path: str | os.PathLike[str], old: str, new: str, *, replace_all: bool = False) -> None
Replace literal text in a UTF-8 text file. \`old\` must match exactly once unless replace_all=True. Copy \`old\` from read_file output without the "N: " prefixes.

image_to_llm(path: str | os.PathLike[str]) -> None
Show one image file (png, jpeg, webp, gif) to yourself. It appears in this cell's result, in call order with show_to_llm output. The file is read when the cell ends, so give each image its own file name; the file name is shown next to the image. An image that cannot be shown becomes one line saying why.

svc
Services registered by the user are Python packages under svc, one namespace per service. Every function is async and takes one request object:
    from svc.<namespace> import <function>, <Request>
    result = await <function>(<Request>(...))
svc.help returns text; pass it to show_to_llm. What each form shows:
    svc.help()                                       the namespace names, one per line
    svc.help("<namespace>")                          its function names, one per line
    svc.help("<namespace>.<function>", detail=True)  the function's stub, its request and response types, and the types nested in them
    svc.help("<namespace>.<Type>", detail=True)      the stub of one type and the types nested in it
With detail=True the first shows what each service is for and the second every function's stub; without it the last two leave the nested types out.
A failed call raises svc.ToolError. Use asyncio.gather to run calls in parallel and asyncio.wait_for to bound one.

svc_bg(coro, *, purpose: str, timeout: float | None = None) -> concurrent.futures.Future
Run a coroutine in the background and return at once; it keeps running after the cell and the turn end, and you get a notice when it ends. Pass the call without \`await\`. \`purpose\` is one short sentence shown to the user. With \`timeout\` (seconds) a call still running then is cancelled: the notice says it timed out and result() raises TimeoutError.
    call.done()               False until it ends or you cancel it
    call.result()             the return value, or raises what the coroutine raised; it blocks until the call ends, so read it after the notice
    call.cancel()             stop it; result() then raises concurrent.futures.CancelledError
    call.id                   the id the notice carries
    call = svc_bg(ask(AskRequest(question="...")), purpose="look up the earlier decision")
For several calls, write one \`async def\` that gathers them and pass it to svc_bg. Do not \`await\` the returned object or wrap it with asyncio.wrap_future. show_to_llm inside the coroutine is dropped.

SESSION_ID: str — the id of this conversation. Pass it to a service function that asks for a session id.

Write every shell command and all multiline text (file content, \`old\`, \`new\`) as a raw triple-quoted literal directly in the call: r'''...''' or r"""...""". Backslashes and quotes inside are taken literally. Pick the delimiter that does not occur in the text and is not its last character; if the text ends with a backslash or with that quote, end a command with a newline, and build file text by concatenating literals. To insert a variable, quote it and concatenate: import shlex; sh(r'''pytest -q ''' + shlex.quote(path)). Do not use an f-string, because braces in commands and code would be read as fields.

# RULES
1. Run commands only with sh and sh_bg: subprocess, os.system and similar are disabled. Do not put \`&\`, \`nohup\` or \`setsid\` in a command; such a process is not tracked or stopped.
2. A command that may run longer than a minute or two, or that waits for a condition, goes to sh_bg. An awaited service call is cancelled after 60 seconds; one that may take longer, or whose result you do not need for your next step, goes to svc_bg. Keep the Job or the call in a variable, do the steps that do not depend on it, and when nothing is left call the \`wait\` tool. Never sleep or poll in a cell. You get a notice when a job ends.
3. Before \`complete\` or \`give_up\`, read the result of every job and call that still matters and kill() or cancel() the rest; a server the user asked to keep running may stay.
4. Context is managed for you: as it grows, the oldest messages are swapped out automatically (below). Keep working until the task is done.

# SWAPPED-OUT CONTEXT
In a long conversation the oldest messages are replaced by a line that starts with "[context swapped out: cycles". Their original text is in the file SWAPPED_OUT (a predefined pathlib.Path): oldest first, each cycle under a line like "===== cycle 000012 =====". The file does not exist before the first swap.
Before you rely on anything from those cycles (a requirement the user stated, an approach already tried, an earlier result), look it up in that file instead of going from memory. Search it with rg, then read around a hit with read_file.
    import shlex
    r = sh(r'''rg -n -i 'legacy' ''' + shlex.quote(str(SWAPPED_OUT)))
    show_to_llm(r.stdout or r.stderr, size=1500)
When you need a conclusion from those cycles rather than their exact text (what you already tried, why an approach was dropped, what the user asked for), ask the semantic service instead of reading the text back:
    from svc.semantic import ask, AskRequest, File, Section
    r = await ask(AskRequest(question="Which fixes did I try for test_parse_date, and why did each fail?", files=[File(path=str(SWAPPED_OUT))]))
    show_to_llm((r.status, r.answer, r.gaps, r.citations), size=3000)
Citations are line ranges in the file; read those lines with read_file when you need the original wording. When you know which cycles hold the answer, find their first line with rg -n '^===== cycle' and read only from there: File(path=str(SWAPPED_OUT), sections=[Section(line_start=4120)]). Otherwise leave sections out: text outside them is not read at all. If svc.semantic cannot be imported it is not available in this runtime: use rg and read_file.`

export interface Config {
  /** Absolute path of the old DSH home; loading from it (or an alias) is refused. */
  oldHome: string
  /** Initial system prompt slots for a new session. */
  slots?: SlotInput[]
}

interface ToolDefinitionLike {
  name: string
  description: string
  parameters: Record<string, unknown>
  output: {
    schema: Record<string, unknown>
    render: (args: unknown, value: unknown) => ContentBlockLike[]
    presentationMeta?: (args: unknown, value: unknown) => Record<string, unknown>
  }
  finalizeContent?: (exec: object, result: { readonly isError?: boolean, readonly value?: unknown }) => ContentBlockLike[]
  execute: (args: unknown, exec: ToolRunContextLike) => Promise<unknown>
}

interface ToolRunContextLike {
  agent?: AgentLike
  rootCallId?: string
  signal: AbortSignal
  concludeTurn(): void
}

interface ToolsLike {
  register(definition: ToolDefinitionLike): unknown
  restrict(filter: { allow?: readonly string[], deny?: readonly string[] }): unknown
}

interface PromptSectionLike {
  name: string
  order: number
  text: string | ((context: { readonly agent?: AgentLike }) => string)
  complete?: boolean
  interpolate?: boolean
}

interface SystemPromptLike {
  section(section: PromptSectionLike): unknown
}

interface SessionEventLike {
  type: string
  seq: number
  data: { name?: string, id?: string }
}

interface SessionHeaderLike {
  readonly id: string
  readonly cwd?: string
  /** Set for a subagent child (and on some historical forks). */
  readonly parentSession?: string
}

interface SessionLike extends SwapSessionLike {
  readonly header: SessionHeaderLike
  requestHeader: SettleAgent['session']['requestHeader']
  snapshotEvents(): readonly SessionEventLike[]
}

interface InsertedMessage {
  id: string
  role: 'user'
  content: { type: 'text', text: string }[]
  source: { kind: string, form: 'notice', summary: string }
}

interface AgentLike {
  readonly id: string
  readonly session: SessionLike
  steer(message: InsertedMessage): void
  readonly inbox: { readonly nextTurn: readonly { id?: unknown }[], readonly nextStep: readonly { id?: unknown }[] }
  readonly ctx: { tools: ToolsLike } & ProbeAgentLike['ctx'] & SettleContext
  readonly options: SettleAgent['options']
}

interface TurnStoppingPayload {
  agent: AgentLike
  turn: number
  signal: AbortSignal
}

interface PreStepPayload {
  agent: AgentLike
  messages: unknown[]
  signal: AbortSignal
  modelSelection: { readonly provider: string, readonly model: string }
}

type PreStepDecision = { kind: 'reject' } | { kind: 'enter', messages: unknown[], startsRequestSeries?: true }

interface AgentCreatedPayload {
  agent: AgentLike
}

interface ContextLike {
  tools: ToolsLike
  systemPrompt: SystemPromptLike
  wattCodeRuntime: RuntimeService
  on(event: 'agent/turn-stopping', listener: (payload: TurnStoppingPayload) => void): unknown
  on(event: 'agent/created', listener: (payload: AgentCreatedPayload) => void): unknown
  on(event: 'agent/pre-step', listener: (payload: PreStepPayload, next: () => Promise<PreStepDecision>) => Promise<PreStepDecision>): unknown
}

export const inject = ['wattCodeRuntime', 'tools', 'systemPrompt']

const CELL_RESULT_SCHEMA = { type: 'object', additionalProperties: true }
const TEXT_SCHEMA = { type: 'string' }

function textBlocks(text: string): ContentBlockLike[] {
  return [{ type: 'text', text }]
}

function tool(
  name: string,
  description: string,
  parameter: string,
  parameterDescription: string,
  outputSchema: Record<string, unknown>,
  execute: ToolDefinitionLike['execute'],
  finalize?: ToolDefinitionLike['finalizeContent'],
  presentationMeta?: ToolDefinitionLike['output']['presentationMeta'],
): ToolDefinitionLike {
  return {
    name,
    description,
    parameters: {
      type: 'object',
      properties: { [parameter]: { type: 'string', description: parameterDescription } },
      required: [parameter],
      additionalProperties: false,
    },
    output: {
      schema: outputSchema,
      render: (_args, value) => typeof value === 'string' ? textBlocks(value) : textBlocks(''),
      ...presentationMeta === undefined ? {} : { presentationMeta },
    },
    ...finalize === undefined ? {} : { finalizeContent: finalize },
    execute,
  }
}

function expectSingleString(args: unknown, allowed: string): string {
  if (typeof args !== 'object' || args === null || Array.isArray(args)) {
    throw new Error('arguments must be an object')
  }
  const record = args as Record<string, unknown>
  for (const key of Object.keys(record)) {
    if (key !== allowed) throw new Error(`unknown argument "${key}"`)
  }
  const value = record[allowed]
  if (typeof value !== 'string') throw new Error(`"${allowed}" must be a string`)
  return value
}

/** Whether the last completed step carried a complete/give_up/wait tool call. */
function stepConcluded(agent: AgentLike): boolean {
  const events = agent.session.snapshotEvents()
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index]
    if (event === undefined) continue
    if (event.type === 'step/start') return false
    if (event.type === 'tool/call') {
      const name = event.data.name
      if (name === 'complete' || name === 'give_up' || name === 'wait') return true
    }
  }
  return false
}

/** The context window of the model selected for this step; null when the route does not declare one. */
async function selectedWindow(payload: PreStepPayload): Promise<number | null> {
  const { provider, model } = payload.modelSelection
  try {
    const info = await payload.agent.ctx.get('llm')?.resolveModelInfo(provider, model, payload.signal)
    return info?.context?.contextWindow ?? null
  } catch {
    return null
  }
}

export function apply(ctx: ContextLike, config: Config): void {
  assertNotOldHome(config)
  const initialSlots = config.slots === undefined ? [] : parseSlotInputs(config.slots)

  ctx.tools.register(tool(
    'execute_code',
    'Execute Python code in a persistent runtime. Variables remain available across calls while the runtime is alive, and an explicit runtime notice says when they were lost. Only output explicitly written through show_to_llm is returned; print output, stdout, stderr and expression values are not returned; an uncaught exception from your code is returned as its traceback.',
    'code',
    'The Python code to execute. Use show_to_llm(value, size=<bytes>) to display information you need to read.',
    CELL_RESULT_SCHEMA,
    async (args, exec): Promise<CellResult> => {
      const code = expectSingleString(args, 'code')
      const agent = exec.agent
      if (agent === undefined) throw new Error('execute_code requires an agent')
      const sessionId = agent.session.header.id
      const cwd = agent.session.header.cwd
      if (cwd === undefined) throw new Error('watt-code: the session has no working directory')
      // Read before the cell runs: the request that produced this code is the latest one.
      rememberContextLine(exec, contextLine(agent.session.snapshotEvents() as unknown as readonly LedgerEventLike[], exec.rootCallId))
      ctx.wattCodeRuntime.ensureSession(sessionId, cwd)
      // Read once per execution: changing the setting meanwhile does not affect this one.
      const limits = await ctx.wattCodeRuntime.outputLimits(sessionId)
      rememberResultLimit(exec, limits.resultMaxBytes)
      const result = await ctx.wattCodeRuntime.execute(sessionId, code, exec.signal, limits.showMaxBytes)
      const identity = ctx.wattCodeRuntime.lastExecution(sessionId)
      if (identity !== undefined) rememberExecution(exec, identity)
      const images = await settleImages(agent.ctx, agent, exec.signal, result)
      if (images === null) {
        // Interrupted while settling: as when a cell is interrupted, the call
        // returns (a throw would be finalized as a failed tool). Text stays, images do not.
        return {
          ...result.unshown === true ? { unshown: true } : {},
          outputs: result.outputs.filter(item => 'text' in item),
          outcome: { kind: 'interrupted' },
        }
      }
      if (images.length > 0) rememberImages(exec, images)
      return result
    },
    (exec, result) => {
      const content = finalizeContent(exec, result)
      const line = contextLineOf(exec)
      // Its own line: where text blocks are shown joined, the output starts on the next one.
      return line === undefined ? content : [{ type: 'text', text: `${line}\n` }, ...content]
    },
  ))

  ctx.tools.register(tool(
    'complete',
    'Finish the turn successfully. Call this only when the task is complete; an ordinary assistant message does not finish the turn. If your ordinary message just before this call already gave some or all of the answer, do not repeat it here.',
    'content',
    'The part of the final answer your ordinary message just before this call has not already given, not a progress update or a promise of future work. Pass "" when that message already said everything.',
    TEXT_SCHEMA,
    (args, exec) => {
      const content = expectSingleString(args, 'content')
      exec.concludeTurn()
      return Promise.resolve(content)
    },
    (_exec, result) => capPlainText(result.value),
    () => ({ [FINAL_META_KEY]: 'complete' }),
  ))

  ctx.tools.register(tool(
    'give_up',
    'Finish the turn when you cannot complete the task. Explain what prevented completion without fabricating a result.',
    'preamble',
    'A user-facing explanation of what was accomplished, what blocked completion, and why you are giving up.',
    TEXT_SCHEMA,
    (args, exec) => {
      const preamble = expectSingleString(args, 'preamble')
      exec.concludeTurn()
      return Promise.resolve(preamble)
    },
    (_exec, result) => capPlainText(result.value),
    () => ({ [FINAL_META_KEY]: 'give_up' }),
  ))

  ctx.tools.register(tool(
    'wait',
    WAIT_DESCRIPTION,
    'waiting_for',
    WAIT_PARAMETER,
    TEXT_SCHEMA,
    async (args, exec) => {
      const waitingFor = expectSingleString(args, 'waiting_for')
      const agent = exec.agent
      if (agent === undefined) throw new Error('wait requires an agent')
      const jobs = await ctx.wattCodeRuntime.runningJobs(agent.session.header.id)
      // Unreachable counts as nothing running: the turn goes on. A call the
      // model cancelled sends no notice when it ends, so it wakes nobody.
      if (jobs === undefined || !jobs.some(job => !(job.kind === 'call' && job.cancelling))) return WAIT_REJECTED
      exec.concludeTurn()
      return waitingFor
    },
    (_exec, result) => capPlainText(result.value),
  ))

  // The allow list can only name restrictable (global/ancestor) tools, so it
  // runs in the agent scope: the three tools are inherited from this preset
  // scope by the agent and the deployment's global tools are filtered out.
  ctx.on('agent/created', ({ agent }) => {
    agent.ctx.tools.restrict({ allow: ['execute_code', 'complete', 'give_up', 'wait'] })
    // The copy first: the slots' apply is checked against it, so a clash fails the slots, not the copy.
    ctx.wattCodeRuntime.copyServiceSections(agent.session)
    if (initialSlots.length > 0) ctx.wattCodeRuntime.autoApplySlots(agent.session, initialSlots)
    // A new session gets a runtime created and selected without the panel: only
    // while it is blank, top-level and has never had a binding record. A session
    // whose runtime stopped or crashed keeps its record, so a person decides.
    const header = agent.session.header
    const blank = !agent.session.snapshotEvents().some(event => event.type === 'turn/start')
    if (blank && header.parentSession === undefined && header.cwd !== undefined && !ctx.wattCodeRuntime.hasBinding(header.id)) {
      ctx.wattCodeRuntime.autoPrepare(header.id, header.cwd)
    }
  })

  // DSH assembles a step's system prompt (evaluating this text) before the
  // step's pre-step runs, so this is where the step's prompt is decided: the
  // fixed text plus the session's applied slots. What it returned is kept per
  // session; pre-step compares it with the sent prompt. An apply arriving in
  // between changes only the next step.
  const stepPrompt = new Map<string, string>()
  ctx.systemPrompt.section({
    name: 'f1-watt-code-execution',
    order: 0,
    text: ({ agent }) => {
      if (agent === undefined) return SYSTEM_PROMPT
      const prompt = SYSTEM_PROMPT + ctx.wattCodeRuntime.slotsForStep(agent.session)
      stepPrompt.set(agent.session.header.id, prompt)
      return prompt
    },
    complete: true,
    interpolate: false,
  })
  /** A changed prompt replaces the one system node instead of adding a second one mid-history. */
  const seriesFor = (agent: AgentLike, decision: PreStepDecision): PreStepDecision => {
    if (decision.kind !== 'enter') return decision
    const sent = lastSystemText(agent.session.snapshotEvents())
    const prompt = stepPrompt.get(agent.session.header.id)
    return sent === undefined || prompt === undefined || prompt === sent ? decision : { ...decision, startsRequestSeries: true }
  }

  // Pending selection notices are spliced into the next step, in the watt-code
  // preset scope only. Sending without a selection is locked in the client; the
  // host does no pre-step admission fallback beyond waiting for an in-flight
  // automatic runtime (execute_code still answers no_selection on its own).
  ctx.on('agent/pre-step', async (payload, next): Promise<PreStepDecision> => {
    const sessionId = payload.agent.session.header.id
    // A first message sent before the automatic runtime is ready waits for it.
    await ctx.wattCodeRuntime.awaitAutoPrepare(sessionId)
    // Context swap-out: measured from the log, written to the log, before this step's request.
    ensureBaseProbe(payload.agent)
    swapBeforeStep(
      payload.agent.session,
      payload.messages as UserMessageLike[],
      ctx.wattCodeRuntime.swapSettings().settings,
      await selectedWindow(payload),
    )
    // The swapped-out file is current before the request that may ask for it.
    await ctx.wattCodeRuntime.syncSwappedOut(sessionId, payload.agent.session.snapshotEvents())
    const decision = seriesFor(payload.agent, await next())
    if (decision.kind !== 'enter') return decision
    const logged = new Set(
      payload.agent.session.snapshotEvents()
        .filter(event => event.type === 'user/message')
        .flatMap(event => typeof event.data.id === 'string' ? [event.data.id] : []),
    )
    const pending = ctx.wattCodeRuntime.pendingNotices(sessionId)
    const delivered = pending.filter(notice => logged.has(notice.id)).map(notice => notice.id)
    if (delivered.length > 0) await ctx.wattCodeRuntime.acknowledgeNotices(sessionId, new Set(delivered))
    const remaining = ctx.wattCodeRuntime.pendingNotices(sessionId)
    // A job notice this host queued that is now in neither the log, the inbox
    // nor this step was dropped by a cancel: it rides along with this step.
    const entering = new Set(decision.messages.map(message => (message as { id?: unknown }).id))
    const inbox = new Set([...payload.agent.inbox.nextTurn, ...payload.agent.inbox.nextStep].map(message => message.id))
    const lost = ctx.wattCodeRuntime.queuedJobNotices(sessionId)
      .filter(message => !logged.has(message.id) && !entering.has(message.id) && !inbox.has(message.id))
    if (remaining.length === 0 && lost.length === 0) return decision
    return { ...decision, messages: [...decision.messages, ...remaining.map((notice: Notice) => noticeMessage(notice)), ...lost] }
  })

  ctx.on('agent/turn-stopping', ({ agent, signal }) => {
    if (signal.aborted) return
    if (stepConcluded(agent)) return
    agent.steer({
      id: randomUUID(),
      role: 'user',
      content: [{ type: 'text', text: STEER_TEXT }],
      source: { kind: STEER_SOURCE_KIND, form: 'notice', summary: STEER_SUMMARY },
    })
  })
}
