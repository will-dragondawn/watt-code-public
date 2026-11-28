import { expect, test } from '@playwright/test'
import type { Locator, Page } from '@playwright/test'
import { spawn } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { createInterface } from 'node:readline'
import { shot } from '../shot'

// service-instructions on the real page, without a model: the Services tab lists what a
// service handed out. Needs, besides WATT_CODE_URL:
//   SI_MOCK_PYTHON  the Python of the test-service environment (runs tests/support/mock_service.py)
const MOCK = resolve(__dirname, '../../support/mock_service.py')
const BAD_ID = 'id must match [a-z][a-z0-9-]* and have at most 64 characters'

const section = (id: string, title = 'Rules', text = '- one') => ({ id, title, text })
// AC-3: one refused value per fixed message, in the sketch's order.
const REFUSED: Array<[string, unknown, string]> = [
  ['not an object', [], 'instructions: not an object'],
  ['version 2', { v: 2, sections: [] }, 'instructions: unsupported version 2'],
  ['an extra key', { v: 1, sections: [], extra: 1 }, 'instructions: unknown key "extra"'],
  ['no version', { sections: [] }, 'instructions: missing "v"'],
  ['no sections', { v: 1 }, 'instructions: missing "sections"'],
  ['sections not a list', { v: 1, sections: {} }, 'instructions: sections must be a list'],
  ['a section that is not an object', { v: 1, sections: [section('a'), 'text'] }, 'instructions: section 2 is not an object'],
  ['a section with an extra key', { v: 1, sections: [{ ...section('a'), order: 1 }] }, 'instructions: section 1 has an unknown or missing key "order"'],
  ['id Using', { v: 1, sections: [section('Using')] }, `instructions: section 1: ${BAD_ID}`],
  ['id of 65 characters', { v: 1, sections: [section('a'.repeat(65))] }, `instructions: section 1: ${BAD_ID}`],
  ['the same id twice', { v: 1, sections: [section('a'), section('a')] }, 'instructions: section 2: id "a" is used twice'],
  ['a title with a line break', { v: 1, sections: [section('a', 'two\nlines')] }, 'instructions: section 1: title must be one non-empty line'],
  ['a blank title', { v: 1, sections: [section('a', '   ')] }, 'instructions: section 1: title must be one non-empty line'],
  ['blank text', { v: 1, sections: [section('a', 'Rules', ' \n ')] }, 'instructions: section 1: text must be a non-empty string'],
]

let dir: string
let file: string
let mock: ChildProcess | undefined

async function startMock(port: number): Promise<string> {
  mock = spawn(process.env.SI_MOCK_PYTHON!, ['-I', MOCK, '--port', String(port), '--instructions-file', file], { stdio: ['ignore', 'pipe', 'inherit'] })
  const child = mock
  return await new Promise((done, fail) => {
    createInterface({ input: child.stdout! }).once('line', done)
    child.once('exit', () => { fail(new Error('the test service did not start')) })
  })
}
const put = (value: unknown): void => { writeFileSync(file, JSON.stringify(value)) }

test.beforeAll(() => {
  dir = mkdtempSync(join(tmpdir(), 'si-walk-'))
  file = join(dir, 'instructions.json')
})
test.afterAll(() => {
  mock?.kill('SIGKILL')
  rmSync(dir, { recursive: true, force: true })
})

/** Click Refresh and wait until the scan it starts has finished. */
async function refresh(page: Page): Promise<void> {
  const view = page.locator('[data-watt-services]')
  await view.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(view).toHaveAttribute('data-watt-services', 'ready', { timeout: 90_000 })
}

/** The summary lines of one service's sections, in page order. */
const summaries = (row: Locator): Locator => row.locator('[data-watt-instruction] > summary')

test('the Services tab lists the instructions each service hands out', async ({ page }, info) => {
  test.setTimeout(600_000)
  const notice = page.getByRole('dialog', { name: 'Preview Notice' })
  await page.addLocatorHandler(notice, () => notice.getByRole('button', { name: 'Continue' }).click())
  page.on('dialog', d => d.accept())
  await page.goto(process.env.WATT_CODE_URL!)
  await expect(page.getByRole('button', { name: 'Send message' })).toBeVisible()
  await page.getByRole('button', { name: 'Open right sidebar' }).click()
  await page.getByRole('button', { name: 'Watt Code runtime' }).click()
  await page.getByRole('tab', { name: 'Services', exact: true }).click()
  const view = page.locator('[data-watt-services]')
  await expect(view).toHaveAttribute('data-watt-services', 'ready', { timeout: 90_000 })
  const service = (name: string): Locator => page.locator(`[data-watt-service="${name}"]`)
  const instructions = (name: string): Locator => page.locator(`[data-watt-instructions="${name}"]`)
  // Start from a home without this registration. The tab's first scan may still be
  // running (the list is empty until it ends): Refresh waits for it and reads the list again.
  await refresh(page)
  if (await service('checker').count()) {
    await service('checker').getByRole('button', { name: 'Remove' }).click()
    await expect(service('checker')).toHaveCount(0)
  }
  await shot(page, info, '01-services-before')

  // AC-3: a test service; every refused value shows its fixed text, and the service stays connected.
  const port = 20000 + Math.floor(Math.random() * 20000)
  put(REFUSED[0][1])
  const url = await startMock(port)
  await page.getByRole('textbox', { name: 'Service name' }).fill('checker')
  await page.getByRole('textbox', { name: 'Service address' }).fill(url)
  await view.getByRole('button', { name: 'Add', exact: true }).first().click()
  await expect(service('checker')).toContainText('Connected · 5 functions', { timeout: 90_000 })
  for (const [label, value, message] of REFUSED) {
    put(value)
    await refresh(page)
    await expect(instructions('checker'), label).toHaveText(`Instructions not used: ${message}`)
    await expect(service('checker'), label).toContainText('Connected · 5 functions')
    await expect(instructions('checker').locator('[data-watt-instruction]'), label).toHaveCount(0)
  }
  await shot(page, info, '05-refused')
  // Three sections, in the service's order, each with its own byte count (UTF-8).
  put({ v: 1, sections: [section('zulu', 'Zulu first', '- z\n- zz'), section('alpha', 'Alpha second', 'é'), section('mike-2', 'Mike third', 'line one\n\n    indented\nline four')] })
  await refresh(page)
  await expect(summaries(service('checker'))).toHaveText(['Zulu first · 8 bytes', 'Alpha second · 2 bytes', 'Mike third · 32 bytes'])
  const mike = instructions('checker').locator('[data-watt-instruction="mike-2"]')
  await mike.locator('summary').click()
  // Line breaks and indentation are kept.
  await expect(mike.locator(':scope > div')).toHaveCSS('white-space', 'pre-wrap')
  await expect(mike.locator(':scope > div')).toHaveCSS('max-height', '240px')
  expect(await mike.locator(':scope > div').innerText()).toBe('line one\n\n    indented\nline four')
  await shot(page, info, '06-three-sections')
  // An empty list and no key: nothing listed.
  put({ v: 1, sections: [] })
  await refresh(page)
  await expect(instructions('checker').locator('[data-watt-instruction]')).toHaveCount(0)
  await expect(service('checker')).not.toContainText('Instructions not used')
  rmSync(file)
  await refresh(page)
  await expect(instructions('checker')).toHaveCount(0)
  await expect(service('checker')).toContainText('Connected · 5 functions')
  await shot(page, info, '07-no-key')

  // AC-4: changed text on Refresh; then on a new runtime's scan, with no Refresh.
  put({ v: 1, sections: [section('rules', 'Rules', 'first text')] })
  await refresh(page)
  await expect(summaries(service('checker'))).toHaveText(['Rules · 10 bytes'])
  const rules = instructions('checker').locator('[data-watt-instruction="rules"]')
  await rules.locator('summary').click()
  await expect(rules.locator(':scope > div')).toHaveText('first text')
  put({ v: 1, sections: [section('rules', 'Rules', 'second text, longer')] })
  await refresh(page)
  await expect(summaries(service('checker'))).toHaveText(['Rules · 19 bytes'])
  await expect(rules.locator(':scope > div')).toHaveText('second text, longer')
  await shot(page, info, '08-refreshed')
  put({ v: 1, sections: [section('rules', 'Rules', 'third text, read by a new runtime')] })
  // A new runtime's start scans every service; the open tab is not touched. (New Session would
  // reuse this blank session and start nothing, so the session's runtime is replaced instead.)
  const composer = page.locator('[data-composer-card]')
  const unlink = composer.locator('[data-watt-runtime-unlink]')
  const create = composer.locator('[data-watt-runtime-create="ready"]')
  // A session left without a runtime (an interrupted run) offers Create & select straight away.
  await expect(unlink.or(create).first()).toBeVisible({ timeout: 30_000 })
  if (await unlink.isVisible()) await unlink.click()
  await create.click()
  await expect(summaries(service('checker'))).toHaveText(['Rules · 33 bytes'], { timeout: 90_000 })
  await expect(rules.locator(':scope > div')).toHaveText('third text, read by a new runtime')
  await shot(page, info, '09-new-runtime-no-refresh')

  // The service goes away: the status says so, the last instructions stay.
  mock!.kill('SIGKILL')
  put({ v: 1, sections: [section('rules', 'Rules', 'never read')] })
  await refresh(page)
  await expect(service('checker')).toContainText('Unreachable')
  await expect(summaries(service('checker'))).toHaveText(['Rules · 33 bytes'])
  await shot(page, info, '10-unreachable-keeps-instructions')

  // R7: after a page reload every section is collapsed.
  await page.reload()
  await expect(page.getByRole('button', { name: 'Send message' })).toBeVisible()
  if (await page.getByRole('button', { name: 'Open right sidebar' }).isVisible()) {
    await page.getByRole('button', { name: 'Open right sidebar' }).click()
    await page.getByRole('button', { name: 'Watt Code runtime' }).click()
  }
  await page.getByRole('tab', { name: 'Services', exact: true }).click()
  await expect(summaries(service('checker'))).toHaveText(['Rules · 33 bytes'], { timeout: 90_000 })
  await expect(page.locator('[data-watt-instruction][open]')).toHaveCount(0)
  await shot(page, info, '11-after-reload')

  await service('checker').getByRole('button', { name: 'Remove' }).click()
  await expect(service('checker')).toHaveCount(0)
})
