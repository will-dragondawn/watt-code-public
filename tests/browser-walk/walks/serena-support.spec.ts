import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { shot } from '../shot'

// serena-support with a real model: register the serena shim off by default, turn it on in
// one session and call its three functions, and check that a second session cannot see it.
// Needs the shim running at SERENA_URL for the watt-code checkout SERENA_PROJECT (its real path),
// and an existing workspace already chosen in the composer (the walk never opens Add workspace).
const SERENA_URL = process.env.SERENA_URL ?? 'http://127.0.0.1:8766/mcp'
const ROOT = process.env.SERENA_PROJECT!
const ASK = 'Call execute_code once with exactly this code, unchanged, then call complete with just "done" (do not summarize the output): '

async function send(page: Page, text: string): Promise<void> {
  const box = page.locator('[contenteditable="true"][role="textbox"]')
  await box.click({ timeout: 15_000 })
  await page.keyboard.insertText(text)
  // Sending is locked until the session's runtime is selected: click until the box is empty.
  await expect(async () => {
    await page.getByRole('button', { name: 'Send message' }).click({ timeout: 2_000 })
    await expect(box).toHaveText('', { timeout: 2_000 })
  }).toPass({ timeout: 60_000 })
}

/** Wait for the turn-th completed turn of this session, open its rows and return the last execute_code output. */
async function output(page: Page, turn: number): Promise<string> {
  await expect(page.getByRole('button', { name: /^Completed in/ })).toHaveCount(turn, { timeout: 180_000 })
  for (const name of [/^Completed in/, /^Called tools/, /^Tool call · execute_code/]) {
    for (const button of await page.getByRole('button', { name }).all()) {
      if (await button.getAttribute('aria-expanded') !== 'true') await button.click()
    }
  }
  const row = page.getByRole('button', { name: /^Tool call · execute_code/ }).last().locator('xpath=..')
  const text = await row.locator(':scope > pre').last().innerText()
  console.log(`--- output, turn ${turn} ---\n${text}\n--- end ---`)
  return text
}

/** Bind the new session's composer to a runtime: one is either selected already or offered by Create & select. */
async function runtime(page: Page): Promise<void> {
  const bound = page.locator('[data-composer-card] [data-watt-runtime-bound]')
  const create = page.getByRole('button', { name: 'Create & select' })
  await expect.poll(async () => (await bound.count()) > 0 || (await create.isVisible()), { timeout: 30_000 }).toBe(true)
  if (await create.isVisible()) await create.click()
  await expect(bound).toBeVisible({ timeout: 30_000 })
}

test('serena is off by default, works where it is turned on, and is absent elsewhere', async ({ page }, info) => {
  test.setTimeout(900_000)
  const notice = page.getByRole('dialog', { name: 'Preview Notice' })
  await page.addLocatorHandler(notice, () => notice.getByRole('button', { name: 'Continue' }).click())
  page.on('dialog', d => d.accept())
  await page.goto(process.env.WATT_CODE_URL!)
  await expect(page.getByRole('button', { name: 'Send message' })).toBeVisible()
  const exit = page.getByRole('button', { name: 'Exit fullscreen' })
  if (await page.getByRole('button', { name: 'Open right sidebar' }).isVisible()) {
    await page.getByRole('button', { name: 'Open right sidebar' }).click()
    await page.getByRole('button', { name: 'Watt Code runtime' }).click()
  }
  if (await exit.isVisible()) await exit.click()

  // Step 3: register serena again, off by default.
  await page.getByRole('tab', { name: 'Services', exact: true }).click()
  const form = page.locator('[data-watt-services]')
  const serena = page.locator('[data-watt-service=serena]')
  // The list loads after the tab opens; an earlier registration must be removed, or Add is refused.
  await serena.waitFor({ timeout: 10_000 }).catch(() => {})
  await shot(page, info, '01-services-before')
  if (await serena.count()) {
    await serena.getByRole('button', { name: 'Remove' }).click()
    await expect(serena).toHaveCount(0)
  }
  const on = form.locator('[data-watt-default-on]').first()
  await expect(on).toBeChecked()
  await on.uncheck()
  await page.getByRole('textbox', { name: 'Service name' }).fill('serena')
  await page.getByRole('textbox', { name: 'Service address' }).fill(SERENA_URL)
  await shot(page, info, '02-services-filled')
  await form.getByRole('button', { name: 'Add', exact: true }).first().click()
  await expect(serena).toContainText('Connected · 3 functions', { timeout: 60_000 })
  await expect(form).not.toContainText('already registered')
  await expect(page.locator('[data-watt-service-default=serena]')).toHaveText('off by default')
  console.log(`--- serena row ---\n${await serena.innerText()}\n--- end ---`)
  await shot(page, info, '03-services-registered')

  // Runtimes created before this registration do not carry it: stop every live one.
  await page.getByRole('tab', { name: 'Runtime', exact: true }).click()
  const stop = page.getByRole('button', { name: 'Stop', exact: true })
  while (await stop.count()) {
    await stop.first().click()
    await page.waitForTimeout(1_500)
  }
  await expect(page.getByText('No live runtimes')).toBeVisible()

  // Step 4: session A, serena turned on.
  await page.getByRole('button', { name: 'New session', exact: true }).filter({ hasText: 'New Session' }).click()
  const chip = page.locator('[data-watt-allowlist=chip]')
  const row = page.locator('[data-watt-allowlist-row=serena]')
  await chip.click()
  await expect(row).toHaveAttribute('aria-checked', 'false')
  await shot(page, info, '04-a-services-default')
  await row.click()
  await expect(row).toHaveAttribute('aria-checked', 'true')
  await shot(page, info, '05-a-serena-on')
  await page.keyboard.press('Escape')
  await runtime(page)
  console.log(`--- session A composer ---\n${await page.locator('[data-composer-card]').ariaSnapshot()}\n--- end ---`)

  await send(page, ASK + 'show_to_llm(svc.help(detail=True), size=50000)')
  const helpAll = await output(page, 1)
  expect.soft(helpAll).toContain('serena')
  expect.soft(helpAll).toContain('Look up code by symbol (classes, functions, methods, ...) in one project')
  await shot(page, info, '06-a-help-all')

  await send(page, ASK + 'show_to_llm(svc.help("serena.find_symbol", detail=True), size=50000)')
  const helpFind = await output(page, 2)
  for (const name of ['FindSymbolRequest', 'FindSymbolResult', 'Symbol']) expect.soft(helpFind).toContain(name)
  await shot(page, info, '07-a-help-find-symbol')

  await send(page, ASK + 'from svc.serena import find_symbol, FindSymbolRequest, get_symbols_overview, GetSymbolsOverviewRequest, find_referencing_symbols, FindReferencingSymbolsRequest; o = await get_symbols_overview(GetSymbolsOverviewRequest(relative_path="packages/dsh-plugin/src/home-guard.ts")); f = await find_referencing_symbols(FindReferencingSymbolsRequest(name_path="call_tool", relative_path="packages/runtime/watt_code_runtime/mcp_http.py")); show_to_llm("\\n".join(sorted(f"{s.name_path} {s.kind} {s.start_line} {s.end_line}" for s in o.symbols) + [f"{x.relative_path} {x.line} {x.symbol.name_path} {x.symbol.kind}" for x in f.references]), size=50000)')
  const overview = await output(page, 3)
  // Line numbers move with the code, so only their presence is checked.
  expect.soft(overview).toMatch(new RegExp([
    '^🔵 \\[INFO\\] HomeGuardConfig Interface \\d+ \\d+',
    'assertNotOldHome Function \\d+ \\d+',
    'realOrResolved Function \\d+ \\d+',
    'packages/runtime/watt_code_runtime/service_client\\.py \\d+ _send/result Variable$',
  ].join('\\n')))
  await shot(page, info, '08-a-overview-references')

  await send(page, ASK + '\n```python\n' + [
    'from svc.serena import find_symbol, FindSymbolRequest',
    'import svc',
    'try:',
    '    await find_symbol(FindSymbolRequest(name_path_pattern="Server", relative_path="../outside.py"))',
    'except svc.ToolError as error:',
    '    show_to_llm(f"ToolError: {error}", size=50000)',
    'r = await find_symbol(FindSymbolRequest(name_path_pattern="no_such_symbol_anywhere"))',
    'show_to_llm(f"after the error: {len(r.symbols)} symbols", size=200)',
  ].join('\n') + '\n```')
  const failure = await output(page, 4)
  expect.soft(failure).toContain(`ToolError: svc.ToolError: serena.find_symbol: Error executing tool find_symbol: ValueError: relative_path='../outside.py' points outside the project root (${ROOT})`)
  expect.soft(failure).toContain('after the error: 0 symbols')
  await shot(page, info, '09-a-error')

  // Step 5: session B, defaults untouched.
  await page.getByRole('button', { name: 'New session', exact: true }).filter({ hasText: 'New Session' }).click()
  await expect(page.getByRole('button', { name: /^Completed in/ })).toHaveCount(0)
  await chip.click()
  await expect(row).toHaveAttribute('aria-checked', 'false')
  console.log(`--- session B services ---\n${await page.locator('[data-watt-allowlist-popover]').ariaSnapshot()}\n--- end ---`)
  await shot(page, info, '10-b-services-default')
  await page.keyboard.press('Escape')
  await runtime(page)

  await send(page, ASK + 'show_to_llm(svc.help(detail=True), size=50000)')
  const helpB = await output(page, 1)
  expect.soft(helpB).not.toContain('serena')
  await shot(page, info, '11-b-help-all')

  await send(page, ASK + '\n```python\n' + [
    'import importlib',
    'for name in ("serena", "ghost"):',
    '    try:',
    '        importlib.import_module(f"svc.{name}")',
    '        show_to_llm(f"import of {name} worked", size=200)',
    '    except Exception as error:',
    '        show_to_llm(f"{type(error).__name__}: {error}", size=2000)',
  ].join('\n') + '\n```')
  // A service that is not on must look exactly like a name that was never registered.
  const importB = await output(page, 2)
  // Both results are lines of the one output block.
  const errors = importB.trim().split('\n').slice(-2)
  expect.soft(errors[0]).toContain("ModuleNotFoundError: No module named 'svc.serena'")
  expect.soft(errors[1]).toBe(errors[0].replace('svc.serena', 'svc.ghost'))
  expect.soft(importB).not.toContain('worked')
  await shot(page, info, '12-b-import')
})
