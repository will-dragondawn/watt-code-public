import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { shot } from '../shot'

// serena-symbol-edits with a real model: register the serena shim again and see ten functions,
// read the help of one editing function, and make one edit by symbol.
// Needs the shim running at SERENA_URL for SERENA_PROJECT, a fresh copy of the shim's
// tests/fixture_project (the walk edits shapes.py there), and an existing workspace already
// chosen in the composer (the walk never opens Add workspace).
const SERENA_URL = process.env.SERENA_URL ?? 'http://127.0.0.1:8767/mcp'
const ROOT = process.env.SERENA_PROJECT!
const ASK = 'Call execute_code once with exactly this code, unchanged, then call complete with just "done" (do not summarize the output): '
const BEFORE = '    shape = Shape()\n    return shape\n'
const AFTER = '    return Shape()\n'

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

test('serena has ten functions, explains an editing function, and edits by symbol', async ({ page }, info) => {
  test.setTimeout(600_000)
  expect(readFileSync(join(ROOT, 'shapes.py'), 'utf8')).toContain(BEFORE)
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

  // Register serena again, off by default: the scan must find ten functions.
  await page.getByRole('tab', { name: 'Services', exact: true }).click()
  const form = page.locator('[data-watt-services]')
  const serena = page.locator('[data-watt-service=serena]')
  // The list loads after the tab opens; an earlier registration must be removed, or Add is refused.
  await serena.waitFor({ timeout: 10_000 }).catch(() => {})
  if (await serena.count()) {
    await serena.getByRole('button', { name: 'Remove' }).click()
    await expect(serena).toHaveCount(0)
  }
  await form.locator('[data-watt-default-on]').first().uncheck()
  await page.getByRole('textbox', { name: 'Service name' }).fill('serena')
  await page.getByRole('textbox', { name: 'Service address' }).fill(SERENA_URL)
  await form.getByRole('button', { name: 'Add', exact: true }).first().click()
  await expect(serena).toContainText('Connected · 10 functions', { timeout: 60_000 })
  console.log(`--- serena row ---\n${await serena.innerText()}\n--- end ---`)
  await shot(page, info, '01-services-registered')

  // Runtimes created before this registration do not carry it: stop every live one.
  await page.getByRole('tab', { name: 'Runtime', exact: true }).click()
  const stop = page.getByRole('button', { name: 'Stop', exact: true })
  while (await stop.count()) {
    await stop.first().click()
    await page.waitForTimeout(1_500)
  }
  await expect(page.getByText('No live runtimes')).toBeVisible()

  // A session with serena turned on.
  await page.getByRole('button', { name: 'New session', exact: true }).filter({ hasText: 'New Session' }).click()
  const row = page.locator('[data-watt-allowlist-row=serena]')
  await page.locator('[data-watt-allowlist=chip]').click()
  await row.click()
  await expect(row).toHaveAttribute('aria-checked', 'true')
  await page.keyboard.press('Escape')
  const bound = page.locator('[data-composer-card] [data-watt-runtime-bound]')
  await page.getByRole('button', { name: 'Create & select' }).click()
  await expect(bound).toBeVisible({ timeout: 30_000 })
  await shot(page, info, '02-session-serena-on')

  await send(page, ASK + 'show_to_llm(svc.help("serena.replace_symbol_body", detail=True), size=50000)')
  const help = await output(page, 1)
  for (const text of [
    'Replaces the body of the given symbol.',
    'ReplaceSymbolBodyRequest',
    'name_path',
    'relative_path',
    'body',
    'EditResult',
    "Serena's own result text.",
    'ChangedFile',
    'What happened to the file.',
    'Unified diff of the file before and after',
  ]) expect.soft(help).toContain(text)
  await shot(page, info, '03-help-replace-symbol-body')

  await send(page, ASK + '\n```python\n' + [
    'from svc.serena import replace_symbol_body, ReplaceSymbolBodyRequest, find_symbol, FindSymbolRequest',
    'r = await replace_symbol_body(ReplaceSymbolBodyRequest(name_path="make_shape", relative_path="shapes.py", body=\'def make_shape():\\n    """A new shape."""\\n    return Shape()\'))',
    'f = await find_symbol(FindSymbolRequest(name_path_pattern="make_shape", relative_path="shapes.py", include_body=True))',
    'show_to_llm("\\n".join([r.message, *(f"{c.relative_path} {c.status}" for c in r.files), r.files[0].diff, f.symbols[0].body]), size=50000)',
  ].join('\n') + '\n```')
  const edit = await output(page, 2)
  expect.soft(edit).toContain('OK\nshapes.py modified\n--- a/shapes.py\n+++ b/shapes.py\n@@ ')
  expect.soft(edit).toContain('-    shape = Shape()\n-    return shape\n+    return Shape()\n')
  expect.soft(edit).toContain('def make_shape():\n    """A new shape."""\n    return Shape()')
  const file = readFileSync(join(ROOT, 'shapes.py'), 'utf8')
  expect.soft(file).toContain(AFTER)
  expect.soft(file).not.toContain(BEFORE)
  await shot(page, info, '04-edit-result')
})
