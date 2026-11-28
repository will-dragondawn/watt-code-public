import { expect, test } from '@playwright/test'
import type { Locator, Page } from '@playwright/test'
import { spawn } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { createInterface } from 'node:readline'
import { shot } from '../shot'

// services-box-collapse on the real page, without a model: the bubble and the box, the section
// rows folded under their service, and the mark on a service whose Update would change this
// session's copy. Needs, besides WATT_CODE_URL:
//   SI_MOCK_PYTHON  the Python of the test-service environment (runs tests/support/mock_service.py)
// The walk starts its own two test services: alpha (one section, on by default) and beta (two
// sections, off by default); beta is registered after the session exists, so its copy is missing.
const MOCK = resolve(__dirname, '../../support/mock_service.py')

const ALPHA = { v: 1, sections: [{ id: 'a', title: 'Alpha rules', text: 'Use alpha first.' }] }
const BETA = { v: 1, sections: [{ id: 'b1', title: 'Beta one', text: 'Beta: one.' }, { id: 'b2', title: 'Beta two', text: 'Beta: two.' }] }
const ROW_DIFFERS = "Differs from the service's current instructions. Update replaces this session's copy."
const COLLAPSED_DIFFERS = "A service's instructions differ from this session's copy"

let dir: string
const mocks: ChildProcess[] = []

/** Start a test service that reads its instructions from `file` on every function list; resolves to its URL. */
async function startMock(file: string): Promise<string> {
  const port = 20000 + Math.floor(Math.random() * 20000)
  const child = spawn(process.env.SI_MOCK_PYTHON!, ['-I', MOCK, '--port', String(port), '--instructions-file', file], { stdio: ['ignore', 'pipe', 'inherit'] })
  mocks.push(child)
  return await new Promise((done, fail) => {
    createInterface({ input: child.stdout! }).once('line', done)
    child.once('exit', () => { fail(new Error('the test service did not start')) })
  })
}

// A wrong assumption about the page fails in seconds, with an error context.
test.use({ actionTimeout: 15_000 })

test.beforeAll(() => { dir = mkdtempSync(join(tmpdir(), 'sbc-walk-')) })
test.afterAll(() => {
  for (const child of mocks) child.kill('SIGKILL')
  rmSync(dir, { recursive: true, force: true })
})

/** Open the runtime panel's Services tab if it is not showing. */
async function servicesTab(page: Page): Promise<void> {
  const tab = page.getByRole('tab', { name: 'Services', exact: true })
  const open = page.getByRole('button', { name: 'Open right sidebar' })
  const runtime = page.getByRole('button', { name: 'Watt Code runtime' })
  await expect(tab.or(open).or(runtime).first()).toBeVisible({ timeout: 30_000 })
  if (await open.isVisible()) {
    await open.click()
    await expect(tab.or(runtime).first()).toBeVisible()
  }
  if (!(await tab.isVisible())) await runtime.click()
  // The tab list animates in: a click that lands before it is selected leaves the Runtime tab showing.
  await expect(tab).toBeVisible()
  await expect.poll(async () => {
    if (await page.locator('[data-watt-services]').count() === 0) await tab.click({ timeout: 15_000 }).catch(() => undefined)
    return page.locator('[data-watt-services]').getAttribute('data-watt-services').catch(() => null)
  }, { timeout: 90_000 }).toBe('ready')
}

/** Close the right sidebar and wait until the box is wide: the chip is what a narrow page shows. */
async function wideView(page: Page): Promise<void> {
  for (let i = 0; i < 8; i++) {
    const close = page.getByRole('button', { name: 'Collapse right sidebar' })
    if (await close.count() > 0) await close.first().click()
    await page.waitForTimeout(800)
    const wide = await page.locator('[data-watt-allowlist=box], [data-watt-allowlist=bubble]').count() > 0
    if (wide && await page.locator('[data-watt-allowlist=chip]').count() === 0) return
  }
  throw new Error('the wide box or bubble did not appear')
}

/** Register a service through the form and wait until it has scanned. */
async function register(page: Page, name: string, file: string, onByDefault: boolean): Promise<void> {
  const view = page.locator('[data-watt-services]')
  writeFileSync(file, JSON.stringify(name === 'alpha' ? ALPHA : BETA))
  const url = await startMock(file)
  const defaultOn = view.locator('[data-watt-default-on]').first()
  await expect(defaultOn).toHaveAttribute('type', 'checkbox')
  if ((await defaultOn.isChecked()) !== onByDefault) await defaultOn.setChecked(onByDefault)
  await page.getByRole('textbox', { name: 'Service name' }).fill(name)
  await page.getByRole('textbox', { name: 'Service address' }).fill(url)
  await view.getByRole('button', { name: 'Add', exact: true }).first().click()
  // The name in the card, then the address that was just added: a registration refused for the
  // name (a leftover from an earlier run) fails here instead of looking like a slow scan.
  const added = page.locator(`[data-watt-service="${name}"]`).last()
  await expect(added).toContainText(url, { timeout: 30_000 })
  await expect(added).toContainText('Connected · 5 functions', { timeout: 90_000 })
}

/** Remove a registration this run added; never called for a name the walk did not create. */
async function removeHere(page: Page, name: string): Promise<void> {
  const service = page.locator(`[data-watt-service="${name}"]`)
  for (let i = 0; i < 3 && await service.count() > 0; i++) {
    await service.first().getByRole('button', { name: 'Remove' }).click()
    await expect(service).toHaveCount(0)
  }
}

/** The walk brings its own services: a registration already under that name is not ours to touch. */
async function mustBeAbsent(page: Page, name: string): Promise<void> {
  // The list arrives after the tab says it is ready; a count read too early would miss the row.
  await expect(page.locator('[data-watt-services]')).toHaveAttribute('data-watt-services', 'ready')
  await page.waitForTimeout(1000)
  const existing = page.locator(`[data-watt-service="${name}"]`)
  expect(await existing.count(), `this instance's registry already has ${name}: start from an empty one`).toBe(0)
}

/** Give one section of a registered service a default order. */
async function sectionDefault(page: Page, key: string, order: number): Promise<void> {
  const field = page.locator(`[data-watt-section-default="${key}"] [data-watt-section-default-order]`)
  await field.fill(String(order))
  await field.press('Enter')
  await expect(field).not.toHaveAttribute('aria-invalid', 'true')
}

/** Press Update where the box offers it, until it offers none: this session's copies are current. */
async function clearMarks(page: Page): Promise<void> {
  const update = page.locator('[data-watt-allowlist-update]')
  for (let i = 0; i < 6; i++) {
    if (await update.count() === 0) return
    await update.first().click()
    await page.waitForTimeout(800)
  }
}

test('the Services box folds, folds its section rows, and marks a copy that differs', async ({ page }, info) => {
  test.setTimeout(300_000)
  await page.setViewportSize({ width: 1740, height: 1000 })
  const notice = page.getByRole('dialog', { name: 'Preview Notice' })
  await page.addLocatorHandler(notice, () => notice.getByRole('button', { name: 'Continue' }).click())
  await page.on('dialog', dialog => dialog.accept())
  await page.goto(process.env.WATT_CODE_URL!)
  await expect(page.getByRole('button', { name: 'Send message' })).toBeVisible()

  const card = page.locator('[data-composer-card]')
  const box = page.locator('[data-watt-allowlist=box]')
  const bubble = page.locator('[data-watt-allowlist=bubble]')
  const row = (name: string): Locator => page.locator(`[data-watt-allowlist-row="${name}"]`)
  const update = (name: string): Locator => page.locator(`[data-watt-allowlist-update="${name}"]`)
  const expand = (name: string): Locator => page.locator(`[data-watt-allowlist-expand="${name}"]`)
  const sectionRows = page.locator('[data-watt-allowlist-section]')
  const count = page.locator('[data-watt-allowlist]').locator('[data-watt-allowlist-count]')
  const storage = () => page.evaluate(() => localStorage.getItem('watt-code:services-box'))

  // 1. alpha, on by default, and no default order for its section yet.
  await servicesTab(page)
  for (const name of ['alpha', 'beta']) await mustBeAbsent(page, name)
  await register(page, 'alpha', join(dir, 'alpha.json'), true)

  // 2. A new browser profile: the box is a bubble at the box's own place, and nothing is stored yet.
  await wideView(page)
  await expect(bubble).toBeVisible()
  await expect(count).toHaveText('1/1')
  expect(await storage()).not.toBe('open')
  await shot(page, info, '01-bubble')
  const place = async () => {
    const [c, b] = [(await card.boundingBox())!, (await bubble.boundingBox())!]
    return { left: Math.abs(c.x + c.width + 16 - b.x), bottom: Math.abs(c.y + c.height - b.y - b.height) }
  }
  expect((await place()).left).toBeLessThanOrEqual(1)
  expect((await place()).bottom).toBeLessThanOrEqual(1)

  // 3. The bubble opens the box there; the collapse button closes it again (R6, R7).
  await bubble.click()
  await expect(box).toBeVisible()
  await expect(page.locator('[data-watt-allowlist-collapse]')).toHaveAttribute('aria-label', 'Collapse')
  expect(await storage()).toBe('open')
  await shot(page, info, '02-box')
  await page.locator('[data-watt-allowlist-collapse]').click()
  await expect(bubble).toBeVisible()
  expect(await storage()).not.toBe('open')
  await page.reload()
  await expect(page.getByRole('button', { name: 'Send message' })).toBeVisible()
  await expect(bubble).toBeVisible()
  await bubble.click()
  await expect(box).toBeVisible()

  // 4. AC-1: the default order arrives while the box is on screen, and nothing else changes.
  //    A create request without the workspace's blank session gives a session made now; its copy
  //    holds no alpha section, because alpha has no default order yet.
  await page.route('**/api/session/create', async (route) => {
    const body = JSON.parse(route.request().postData()!)
    delete body.payload.args.request.sessionId
    await route.continue({ postData: JSON.stringify(body) })
  })
  const created = page.waitForResponse('**/api/session/create')
  await page.getByRole('button', { name: 'New session', exact: true }).filter({ hasText: 'New Session' }).click()
  expect((await created).ok()).toBe(true)
  await page.unrouteAll()
  await wideView(page)
  await expect(row('alpha')).toHaveAttribute('aria-checked', 'true')
  await expect(update('alpha')).toHaveCount(0)
  await expect(page.locator('[data-watt-allowlist-stale]')).toHaveCount(0)
  // No section in this session's copy means nothing to fold: a service without sections has no expand
  // button (R5). Without this, an implementation that draws the button everywhere would still pass.
  await expect(expand('alpha')).toHaveCount(0)
  // The default order is written in the Services tab; the box re-reads the host's answer and marks the row.
  await servicesTab(page)
  await sectionDefault(page, 'alpha/a', 150)
  await wideView(page)
  await expect(update('alpha')).toBeVisible()
  await expect(page.locator('[data-watt-allowlist-stale]')).toHaveCount(1)
  const alphaName = page.locator('[data-watt-allowlist-stale] [data-watt-allowlist-row="alpha"] span').first()
  await expect(alphaName).toHaveAttribute('title', ROW_DIFFERS)
  await shot(page, info, '03-default-order-marks')
  // Update takes it: no mark, and the section is the session's own, folded under its row (R4, R5).
  await update('alpha').click()
  await expect(update('alpha')).toHaveCount(0)
  await expect(page.locator('[data-watt-allowlist-stale]')).toHaveCount(0)
  await expect(sectionRows).toHaveCount(0)
  await expect(expand('alpha')).toHaveAttribute('aria-expanded', 'false')
  await expand('alpha').click()
  await expect(page.locator('[data-watt-allowlist-section="alpha/a"]')).toBeVisible()
  await expand('alpha').click()

  // 5. beta arrives after this session's copy was made, so Update would change that copy; it is off (R3, R4).
  await servicesTab(page)
  await register(page, 'beta', join(dir, 'beta.json'), false)
  await sectionDefault(page, 'beta/b1', 250)
  await sectionDefault(page, 'beta/b2', 260)
  // The default orders written in the tab reach the box with no reload and no reopen: off, it is
  // not marked yet, and the mark comes from the switch alone (R3, R4).
  await wideView(page)
  await expect(row('beta')).toHaveAttribute('aria-checked', 'false')
  await expect(update('beta')).toHaveCount(0)
  await expect(page.locator('[data-watt-allowlist-stale]')).toHaveCount(0)

  // 6. Opened, it is marked: the name takes the error colour and says why, and Update appears.
  await row('beta').click()
  await expect(row('beta')).toHaveAttribute('aria-checked', 'true')
  await expect(update('beta')).toBeVisible()
  const name = page.locator('[data-watt-allowlist-stale] [data-watt-allowlist-row="beta"] span').first()
  await expect(name).toHaveAttribute('title', ROW_DIFFERS)
  await shot(page, info, '04-marked')

  // 7. The folded bubble is marked too (R8), and says so on hover.
  await page.locator('[data-watt-allowlist-collapse]').click()
  await expect(bubble).toHaveAttribute('data-watt-allowlist-stale', '')
  await expect(bubble).toHaveAttribute('title', COLLAPSED_DIFFERS)
  await bubble.click()
  await expect(box).toBeVisible()

  // 8. Closed again, nothing is marked; opened again, it is (R3).
  await row('beta').click()
  await expect(update('beta')).toHaveCount(0)
  await expect(page.locator('[data-watt-allowlist-stale]')).toHaveCount(0)
  await row('beta').click()
  await expect(update('beta')).toBeVisible()

  // 9. A narrow page keeps its chip and popover, marked the same way, with no collapse button (R9).
  await page.setViewportSize({ width: 1090, height: 900 })
  const chip = page.locator('[data-watt-allowlist=chip]')
  await expect(chip).toHaveAttribute('data-watt-allowlist-stale', '')
  await expect(chip).toHaveAttribute('title', COLLAPSED_DIFFERS)
  await chip.click()
  const popover = page.locator('[data-watt-allowlist-popover]')
  await expect(popover.locator('[data-watt-allowlist-update="beta"]')).toBeVisible()
  await expect(popover.locator('[data-watt-allowlist-expand="alpha"]')).toHaveCount(1)
  await expect(popover.locator('[data-watt-allowlist-collapse]')).toHaveCount(0)
  await shot(page, info, '05-narrow-marked')
  const before = await storage()
  await page.keyboard.press('Escape')
  expect(await storage()).toBe(before)
  await page.setViewportSize({ width: 1740, height: 1000 })
  await wideView(page)

  // 10. Update makes this session's copy current: no mark, and beta's rows fold under it (R4, R5).
  await clearMarks(page)
  await expect(update('beta')).toHaveCount(0)
  await expect(sectionRows).toHaveCount(0)
  await expect(expand('alpha')).toHaveAttribute('aria-expanded', 'false')
  await expect(expand('alpha')).toHaveAttribute('aria-label', "Show alpha's instructions")
  await expand('beta').click()
  await expect(expand('beta')).toHaveAttribute('aria-expanded', 'true')
  await expect(expand('beta')).toHaveAttribute('aria-label', "Hide beta's instructions")
  await expect(page.locator('[data-watt-allowlist-section="beta/b1"]')).toBeVisible()
  await expect(page.locator('[data-watt-allowlist-section="beta/b2"]')).toBeVisible()
  await expect(page.locator('[data-watt-allowlist-section="alpha/a"]')).toHaveCount(0)
  await shot(page, info, '06-beta-expanded')

  // 11. A section's own controls work from there, and the fold is not kept (R5).
  const include = page.locator('[data-watt-allowlist-section="beta/b2"] input[type=checkbox]')
  await expect(include).toBeChecked()
  // A click, not uncheck(): the box flips it only when the host's answer comes back.
  await include.click()
  await expect(include).not.toBeChecked()
  await page.reload()
  await expect(page.getByRole('button', { name: 'Send message' })).toBeVisible()
  await expect(page.locator('[data-watt-allowlist-section]')).toHaveCount(0)
  await expect(expand('beta')).toHaveAttribute('aria-expanded', 'false')

  // 12. Any value but `open` is collapsed (R7).
  await page.evaluate(() => localStorage.setItem('watt-code:services-box', 'nonsense'))
  await page.reload()
  await expect(bubble).toBeVisible()

  // 13. With no usable storage at all it still folds, still opens, and its switches still work (R7).
  await page.addInitScript(() => {
    const fail = () => { throw new Error('storage is not available') }
    Object.defineProperty(window, 'localStorage', { configurable: true, get: () => ({ getItem: fail, setItem: fail }) })
  })
  await page.reload()
  await expect(bubble).toBeVisible()
  await bubble.click()
  await expect(box).toBeVisible()
  await page.locator('[data-watt-allowlist-collapse]').click()
  await expect(bubble).toBeVisible()
  await bubble.click()
  await expect(count).toHaveText('2/2')
  await row('alpha').click()
  await expect(count).toHaveText('1/2')
  await row('alpha').click()
  await expect(count).toHaveText('2/2')
  await shot(page, info, '07-no-storage')

  // 14. Take out the two registrations this run added. Nothing else is touched: a name the walk did
  // not create is a reason to stop (step 1), never a row to remove.
  await servicesTab(page)
  for (const name of ['alpha', 'beta']) await removeHere(page, name)
  await expect(page.locator('[data-watt-service]')).toHaveCount(0)
})
