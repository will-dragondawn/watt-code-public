import { expect, test } from '@playwright/test'
import type { Locator, Page } from '@playwright/test'
import { spawn } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { createInterface } from 'node:readline'
import { shot } from '../shot'

// service-instructions-prompt on the real page, without a model: the Services tab's section
// defaults, the session's Services box, the slots overlay, and Update. Needs, besides WATT_CODE_URL:
//   SI_MOCK_PYTHON  the Python of the test-service environment (runs tests/support/mock_service.py)
// The walk starts its own two test services: alpha (one section, on by default) and beta (two
// sections, off by default).
const MOCK = resolve(__dirname, '../../support/mock_service.py')

const ALPHA = { v: 1, sections: [{ id: 'a', title: 'Alpha rules', text: 'Use alpha first.' }] }
const ALPHA_REWRITTEN = { v: 1, sections: [{ id: 'a', title: 'Alpha rules', text: 'Use alpha first, rewritten.' }] }
const BETA = { v: 1, sections: [{ id: 'b1', title: 'Beta one', text: 'Beta: one.' }, { id: 'b2', title: 'Beta two', text: 'Beta: two.' }] }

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

test.beforeAll(() => { dir = mkdtempSync(join(tmpdir(), 'sip-walk-')) })
test.afterAll(() => {
  for (const child of mocks) child.kill('SIGKILL')
  rmSync(dir, { recursive: true, force: true })
})

/** Click the Services tab's Refresh and wait until the scan it starts has finished. */
async function refresh(page: Page): Promise<void> {
  const view = page.locator('[data-watt-services]')
  await view.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(view).toHaveAttribute('data-watt-services', 'ready', { timeout: 90_000 })
}

/** Open the runtime panel's Services tab if it is not showing. */
async function servicesTab(page: Page): Promise<void> {
  const tab = page.getByRole('tab', { name: 'Services', exact: true })
  const open = page.getByRole('button', { name: 'Open right sidebar' })
  const runtime = page.getByRole('button', { name: 'Watt Code runtime' })
  // After a reload the sidebar comes back as it was, but not at once: wait for one of the three.
  await expect(tab.or(open).or(runtime).first()).toBeVisible({ timeout: 30_000 })
  if (await open.isVisible()) {
    await open.click()
    // The sidebar may come back with the runtime panel already showing.
    await expect(tab.or(runtime).first()).toBeVisible()
  }
  if (!(await tab.isVisible())) await runtime.click()
  await tab.click({ timeout: 15_000 })
  await expect(page.locator('[data-watt-services]')).toHaveAttribute('data-watt-services', 'ready', { timeout: 90_000 })
}

/** Reload the page and show the Services tab again. */
async function reloadServices(page: Page): Promise<void> {
  await page.reload()
  await expect(page.getByRole('button', { name: 'Send message' })).toBeVisible()
  await servicesTab(page)
}

/** Type into an input and press Enter. */
async function enter(input: Locator, value: string): Promise<void> {
  await input.fill(value)
  await input.press('Enter')
}

/** The overlay's rows and service rows in page order: `row:<order>` or `service:<source>:<order>`. */
async function sequence(popover: Locator): Promise<string[]> {
  return await popover.locator('[data-watt-slot-row], [data-watt-slot-service]').evaluateAll(items => items.map((item) => {
    const service = item.getAttribute('data-watt-slot-service')
    if (service !== null) return `service:${service}:${item.querySelector('[data-watt-slot-service-order]')!.textContent!}`
    return `row:${(item.querySelector('[data-watt-slot-order]') as HTMLInputElement).value}`
  }))
}

test('service sections carry an order and each session keeps its own copy', async ({ page }, info) => {
  test.setTimeout(180_000)
  await page.setViewportSize({ width: 1740, height: 1000 })
  const notice = page.getByRole('dialog', { name: 'Preview Notice' })
  await page.addLocatorHandler(notice, () => notice.getByRole('button', { name: 'Continue' }).click())
  page.on('dialog', d => d.accept())
  page.on('console', (m) => { if (m.type() === 'error') console.log('CONSOLE ERROR', m.text()) })
  page.on('request', (r) => { if (r.method() === 'POST' && (r.postData() ?? '').includes('slots.apply')) console.log('SLOTS APPLY', r.url(), r.postData()) })
  await page.goto(process.env.WATT_CODE_URL!)
  await expect(page.getByRole('button', { name: 'Send message' })).toBeVisible()
  await servicesTab(page)
  const view = page.locator('[data-watt-services]')
  const service = (name: string): Locator => page.locator(`[data-watt-service="${name}"]`)
  // Start from a home without these two registrations (the first scan may still be running).
  await refresh(page)
  for (const name of ['alpha', 'beta']) {
    if (await service(name).count()) {
      await service(name).getByRole('button', { name: 'Remove' }).click()
      await expect(service(name)).toHaveCount(0)
    }
  }

  // Register alpha on by default and beta off by default through the form.
  const alphaFile = join(dir, 'alpha.json')
  const betaFile = join(dir, 'beta.json')
  writeFileSync(alphaFile, JSON.stringify(ALPHA))
  writeFileSync(betaFile, JSON.stringify(BETA))
  for (const [name, file, on] of [['alpha', alphaFile, true], ['beta', betaFile, false]] as const) {
    const url = await startMock(file)
    const defaultOn = view.locator('[data-watt-default-on]').first()
    await expect(defaultOn).toBeChecked()
    if (!on) await defaultOn.uncheck()
    await page.getByRole('textbox', { name: 'Service name' }).fill(name)
    await page.getByRole('textbox', { name: 'Service address' }).fill(url)
    await view.getByRole('button', { name: 'Add', exact: true }).first().click()
    await expect(service(name)).toContainText('Connected · 5 functions', { timeout: 90_000 })
  }
  await expect(page.locator('[data-watt-service-default=beta]')).toHaveText('off by default')
  await shot(page, info, '01-registered')

  // A. Section defaults in the Services tab.
  const defaults = (key: string): Locator => page.locator(`[data-watt-section-default="${key}"]`)
  const defaultOrder = (key: string): Locator => defaults(key).locator('[data-watt-section-default-order]')
  for (const key of ['alpha/a', 'beta/b1', 'beta/b2']) {
    await expect(defaults(key), key).toBeVisible()
    // The defaults sit under the section's own entry.
    await expect(service(key.split('/')[0]).locator(`[data-watt-instruction="${key.split('/')[1]}"]`), key).toHaveCount(1)
    await expect(defaults(key).getByText('Default order'), key).toBeVisible()
    await expect(defaults(key).locator('[data-watt-section-default-include]'), key).toBeChecked()
    // Step 1: an empty order is marked invalid.
    await expect(defaultOrder(key), key).toHaveValue('')
    await expect(defaultOrder(key), key).toHaveAttribute('aria-invalid', 'true')
  }
  await shot(page, info, '02-defaults-empty')

  // Step 2: 150 is saved and survives Refresh; then 250 and 260 for beta.
  await enter(defaultOrder('alpha/a'), '150')
  await expect(defaultOrder('alpha/a')).toHaveAttribute('aria-invalid', 'false')
  await refresh(page)
  await expect(defaultOrder('alpha/a')).toHaveValue('150')
  await expect(defaultOrder('alpha/a')).toHaveAttribute('aria-invalid', 'false')
  await enter(defaultOrder('beta/b1'), '250')
  await enter(defaultOrder('beta/b2'), '260')
  await refresh(page)
  await expect(defaultOrder('beta/b1')).toHaveValue('250')
  await expect(defaultOrder('beta/b2')).toHaveValue('260')
  await shot(page, info, '03-defaults-saved')

  // Step 3: abc and 10000 are marked invalid and not saved.
  await enter(defaultOrder('beta/b2'), 'abc')
  await expect(defaultOrder('beta/b2')).toHaveAttribute('aria-invalid', 'true')
  await enter(defaultOrder('beta/b2'), '10000')
  await expect(defaultOrder('beta/b2')).toHaveAttribute('aria-invalid', 'true')
  await shot(page, info, '04-default-invalid')
  // Refresh leaves the typed text in the field, still marked invalid.
  await refresh(page)
  await expect(defaultOrder('beta/b2'), 'after Refresh').toHaveValue('10000')
  await expect(defaultOrder('beta/b2'), 'after Refresh').toHaveAttribute('aria-invalid', 'true')
  // Nothing was saved: a reload reads the registry afresh.
  await reloadServices(page)
  await expect(defaultOrder('beta/b2'), 'after a reload').toHaveValue('260')

  // Step 4: another service's default order is refused, with the reason.
  await enter(defaultOrder('beta/b1'), '150')
  await expect(defaults('beta/b1').locator('[data-watt-section-default-refusal]')).toHaveText('order 150 is already the default order of service alpha/a')
  // While the refusal is shown the field is marked invalid.
  await expect(defaultOrder('beta/b1')).toHaveValue('150')
  await expect(defaultOrder('beta/b1')).toHaveAttribute('aria-invalid', 'true')
  await shot(page, info, '05-default-refused')
  // Typing in the field clears the refusal (the stored value, so leaving the field saves nothing).
  await defaultOrder('beta/b1').fill('250')
  await expect(defaults('beta/b1').locator('[data-watt-section-default-refusal]')).toHaveCount(0)
  await reloadServices(page)
  await expect(defaultOrder('beta/b1'), 'after a reload').toHaveValue('250')
  await expect(defaultOrder('beta/b1'), 'after a reload').toHaveAttribute('aria-invalid', 'false')
  await expect(defaultOrder('alpha/a')).toHaveValue('150')

  // B. A new session. New Session would return to the workspace's blank session (made before
  // these defaults), so its create request is sent without naming that blank: the host then
  // creates a session, as it does when the workspace has no blank.
  await page.route('**/api/session/create', async (route) => {
    const body = JSON.parse(route.request().postData()!)
    delete body.payload.args.request.sessionId
    await route.continue({ postData: JSON.stringify(body) })
  })
  const created = page.waitForResponse('**/api/session/create')
  await page.getByRole('button', { name: 'New session', exact: true }).filter({ hasText: 'New Session' }).click()
  expect((await created).ok()).toBe(true)
  await page.unrouteAll()
  const box = page.locator('[data-watt-allowlist="box"]')
  const section = (key: string): Locator => page.locator(`[data-watt-allowlist-section="${key}"]`)
  const sectionOrder = (key: string): Locator => section(key).locator('[data-watt-allowlist-section-order]')
  const sectionInclude = (key: string): Locator => section(key).getByRole('checkbox')
  const refusal = page.locator('[data-watt-allowlist-refusal]')
  await expect(box).toBeVisible({ timeout: 30_000 })
  /** Show the box itself: with the right sidebar open the chat may be too narrow for it. */
  const wideBox = async (): Promise<void> => {
    const collapse = page.getByRole('button', { name: 'Collapse right sidebar' })
    if (await collapse.isVisible()) await collapse.click()
    await expect(box).toBeVisible()
  }
  /** What the box shows: its text, every field's value or state, and its colours (not its position). */
  const boxState = async (): Promise<string> => JSON.stringify([await box.innerText(), await box.locator('input').evaluateAll(items =>
    items.map(item => (item as HTMLInputElement).type === 'checkbox' ? String((item as HTMLInputElement).checked) : (item as HTMLInputElement).value)), (await box.getAttribute('style'))!.replace(/(left|top): [\d.]+px; /g, '')])

  // Step 5: the copy taken at creation, under each service row; beta's shown although it is off.
  await expect(section('alpha/a')).toBeVisible({ timeout: 30_000 })
  await expect(sectionInclude('alpha/a')).toBeChecked()
  await expect(section('alpha/a')).toContainText('Alpha rules')
  await expect(sectionOrder('alpha/a')).toHaveValue('150')
  await expect(page.locator('[data-watt-allowlist-row="beta"]')).toHaveAttribute('aria-checked', 'false')
  await expect(sectionOrder('beta/b1')).toHaveValue('250')
  await expect(sectionOrder('beta/b2')).toHaveValue('260')
  await expect(section('beta/b1')).toContainText('Beta one')
  await expect(section('beta/b2')).toContainText('Beta two')
  for (const name of ['alpha', 'beta']) await expect(box.locator(`[data-watt-allowlist-update="${name}"]`)).toHaveText('Update')
  // The sections follow their service's row.
  const boxOrder = await box.locator('[data-watt-allowlist-row], [data-watt-allowlist-section]').evaluateAll(items =>
    items.map(item => item.getAttribute('data-watt-allowlist-row') ?? item.getAttribute('data-watt-allowlist-section')))
  expect(boxOrder.slice(boxOrder.indexOf('alpha'), boxOrder.indexOf('alpha') + 2)).toEqual(['alpha', 'alpha/a'])
  expect(boxOrder.slice(boxOrder.indexOf('beta'), boxOrder.indexOf('beta') + 3)).toEqual(['beta', 'beta/b1', 'beta/b2'])
  await shot(page, info, '06-box-sections')

  // Step 6: a saved order stays after a reload; a clash is refused; a later save clears the reason.
  await enter(sectionOrder('alpha/a'), '950')
  await expect(sectionOrder('alpha/a')).toHaveValue('950')
  await expect(refusal).toHaveCount(0)
  await page.reload()
  await expect(sectionOrder('alpha/a')).toHaveValue('950', { timeout: 30_000 })
  await enter(sectionOrder('beta/b1'), '950')
  await expect(refusal).toHaveText('order 950 is used by both service alpha/a and service beta/b1')
  // The refused order stays in the field, marked as not saved.
  await expect(sectionOrder('beta/b1')).toHaveValue('950')
  await expect(sectionOrder('beta/b1')).toHaveAttribute('aria-invalid', 'true')
  await expect(sectionOrder('alpha/a')).toHaveAttribute('aria-invalid', 'false')
  await shot(page, info, '07-box-refused')
  // One click on the include box saves it, also right after a refusal (leaving the field sends nothing again).
  await sectionInclude('beta/b2').click()
  await expect(sectionInclude('beta/b2')).not.toBeChecked()
  await expect(refusal).toHaveCount(0)
  await shot(page, info, '09-box-untick-clears-refusal')
  await page.reload()
  await expect(sectionOrder('beta/b1')).toHaveValue('250', { timeout: 30_000 })
  await expect(sectionInclude('beta/b2')).not.toBeChecked()
  await expect(sectionOrder('alpha/a')).toHaveValue('950')

  // Step 7: the service switch is never refused.
  const betaRow = page.locator('[data-watt-allowlist-row="beta"]')
  await betaRow.click()
  await expect(betaRow).toHaveAttribute('aria-checked', 'true')
  await expect(refusal).toHaveCount(0)
  await betaRow.click()
  await expect(betaRow).toHaveAttribute('aria-checked', 'false')
  await expect(refusal).toHaveCount(0)
  await shot(page, info, '10-switch-not-refused')

  // Step 8: narrow, the chip's popover has the same section rows and Update buttons.
  await servicesTab(page)
  await page.setViewportSize({ width: 1090, height: 900 })
  const chip = page.locator('[data-watt-allowlist="chip"]')
  await expect(chip).toBeVisible()
  await chip.click()
  const popup = page.locator('[data-watt-allowlist-popover]')
  await expect(popup.locator('[data-watt-allowlist-section]')).toHaveCount(await page.locator('[data-watt-allowlist-section]').count())
  for (const [key, order] of [['alpha/a', '950'], ['beta/b1', '250'], ['beta/b2', '260']]) {
    await expect(popup.locator(`[data-watt-allowlist-section="${key}"] [data-watt-allowlist-section-order]`), key).toHaveValue(order)
  }
  await expect(popup.locator('[data-watt-allowlist-section="beta/b2"]').getByRole('checkbox')).not.toBeChecked()
  for (const name of ['alpha', 'beta']) await expect(popup.locator(`[data-watt-allowlist-update="${name}"]`)).toHaveText('Update')
  await shot(page, info, '11-narrow-popover')
  await page.keyboard.press('Escape')
  await expect(popup).toHaveCount(0)
  await page.setViewportSize({ width: 1740, height: 1000 })
  await wideBox()

  // C. The slots overlay.
  const bubble = page.locator('[data-watt-slots-bubble]')
  const overlay = page.locator('[data-watt-slots-popover]')
  const serviceRow = overlay.locator('[data-watt-slot-service="alpha/a"]')
  const openOverlay = async (): Promise<void> => {
    await bubble.click()
    await expect(overlay).toBeVisible()
    await expect(serviceRow).toBeVisible()
  }
  const closeOverlay = async (): Promise<void> => {
    await overlay.getByRole('button', { name: 'Close without applying' }).click()
    await expect(overlay).toHaveCount(0)
  }
  await expect(bubble).toHaveText('# +1')

  // Step 9: order inputs, no handle, the service section read-only in its place.
  await openOverlay()
  for (const row of await overlay.locator('[data-watt-slot-row]').all()) await expect(row.locator('[data-watt-slot-order]')).toHaveCount(1)
  await expect(page.locator('[data-watt-slot-handle]')).toHaveCount(0)
  await expect(serviceRow).toContainText('service alpha · Alpha rules')
  await expect(serviceRow.locator('[data-watt-slot-service-order]')).toHaveText('950')
  await expect(serviceRow).toContainText('Set in the Services box')
  await expect(serviceRow.locator('input, textarea, select, button')).toHaveCount(0)
  await expect(overlay.locator('[data-watt-slot-service^="beta/"]')).toHaveCount(0)
  await shot(page, info, '12-overlay-service-row')

  // Step 10: a missing, clashing or out-of-range order refuses the whole Apply, under the row.
  const apply = overlay.locator('[data-watt-slots-apply]')
  const row = (index: number): Locator => overlay.locator(`[data-watt-slot-row="${index}"]`)
  await overlay.locator('[data-watt-slot-add]').click()
  await row(0).locator('[data-watt-slot-value]').fill('First text section.')
  await apply.click()
  await expect(row(0).locator('[data-watt-slot-issue="missing-order"]')).toHaveText('section 1 has no order')
  await shot(page, info, '13-overlay-missing-order')
  await row(0).locator('[data-watt-slot-order]').fill('950')
  await apply.click()
  await expect(row(0).locator('[data-watt-slot-issue="duplicate-order"]')).toHaveText('order 950 is used by both section 1 and service alpha/a')
  await shot(page, info, '14-overlay-duplicate-order')
  await row(0).locator('[data-watt-slot-order]').fill('10000')
  await apply.click()
  await expect(row(0).locator('[data-watt-slot-issue="bad-order"]')).toHaveText('section 1: order must be an integer from 0 to 9999')
  await shot(page, info, '15-overlay-bad-order')
  await expect(bubble).toHaveText('# +1')

  // Step 11: accepted, rows sorted by order; the bubble counts the slots and the service sections in the prompt.
  await row(0).locator('[data-watt-slot-order]').fill('300')
  // While a number is being typed nothing moves: the service row stays where it was until the field is left.
  const whileTyping = await sequence(overlay)
  expect(whileTyping).toEqual(['service:alpha/a:950', 'row:300'])
  await row(0).locator('[data-watt-slot-order]').press('Tab')
  expect(await sequence(overlay)).toEqual(['row:300', 'service:alpha/a:950'])
  await overlay.locator('[data-watt-slot-add]').click()
  await row(1).locator('[data-watt-slot-value]').fill('Second text section.')
  await row(1).locator('[data-watt-slot-order]').fill('100')
  // Leaving the order field puts the rows in prompt order, before any Apply.
  await row(1).locator('[data-watt-slot-order]').press('Tab')
  expect(await sequence(overlay)).toEqual(['row:100', 'row:300', 'service:alpha/a:950'])
  await expect(row(0).locator('[data-watt-slot-value]')).toHaveValue('Second text section.')
  await shot(page, info, '16-overlay-sorted-before-apply')
  await apply.click()
  await expect(overlay).toHaveCount(0)
  await expect(bubble).toHaveText('# +3')
  // The bubble counts what is in the prompt: two slots and alpha/a; opening beta adds its included section.
  await page.locator('[data-watt-allowlist-row="beta"] input').click()
  await expect(bubble).toHaveText('# +4')
  await page.locator('[data-watt-allowlist-row="beta"] input').click()
  await expect(bubble).toHaveText('# +3')
  await openOverlay()
  expect(await sequence(overlay)).toEqual(['row:100', 'row:300', 'service:alpha/a:950'])
  await expect(row(0).locator('[data-watt-slot-value]')).toHaveValue('Second text section.')
  await shot(page, info, '16-overlay-applied')
  await closeOverlay()
  await wideBox()
  await enter(sectionOrder('alpha/a'), '200')
  await expect(sectionOrder('alpha/a')).toHaveValue('200')
  await expect(refusal).toHaveCount(0)
  await openOverlay()
  expect(await sequence(overlay)).toEqual(['row:100', 'service:alpha/a:200', 'row:300'])
  await expect(serviceRow).toContainText('16 bytes · Set in the Services box')
  await shot(page, info, '17-overlay-service-between')
  await closeOverlay()

  // D. Step 12: the service's text changes; the session's copy does not, and nothing says so.
  const boxBefore = await boxState()
  const bubbleBefore = await bubble.getAttribute('data-watt-slots-bubble')
  writeFileSync(alphaFile, JSON.stringify(ALPHA_REWRITTEN))
  await servicesTab(page)
  await refresh(page)
  const alphaSection = service('alpha').locator('[data-watt-instruction="a"]')
  await expect(alphaSection.locator('summary')).toHaveText('Alpha rules · 27 bytes')
  await alphaSection.locator('summary').click()
  await expect(alphaSection.locator(':scope > div')).toHaveText('Use alpha first, rewritten.')
  await shot(page, info, '18-services-tab-new-text')
  await page.waitForTimeout(2_000)
  await wideBox()
  expect(await boxState()).toBe(boxBefore)
  expect(await bubble.getAttribute('data-watt-slots-bubble')).toBe(bubbleBefore)
  await expect(bubble).toHaveText('# +3')
  await openOverlay()
  await expect(serviceRow).toContainText('16 bytes · Set in the Services box')
  await expect(serviceRow.locator('[data-watt-slot-service-order]')).toHaveText('200')
  await shot(page, info, '19-upstream-changed-no-sign')
  await closeOverlay()

  // Step 13: Update brings the new text in and keeps the session's order.
  await box.locator('[data-watt-allowlist-update="alpha"]').click()
  await expect(refusal).toHaveCount(0)
  await expect(sectionOrder('alpha/a')).toHaveValue('200')
  await openOverlay()
  await expect(serviceRow).toContainText('27 bytes · Set in the Services box')
  await expect(serviceRow.locator('[data-watt-slot-service-order]')).toHaveText('200')
  expect(await sequence(overlay)).toEqual(['row:100', 'service:alpha/a:200', 'row:300'])
  await shot(page, info, '20-after-update')
  await closeOverlay()

  // Leave the home without the two test registrations.
  await servicesTab(page)
  for (const name of ['alpha', 'beta']) {
    await service(name).getByRole('button', { name: 'Remove' }).click()
    await expect(service(name)).toHaveCount(0)
  }
})
