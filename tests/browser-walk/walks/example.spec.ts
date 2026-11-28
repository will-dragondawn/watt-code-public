import { expect, test } from '@playwright/test'
import { shot } from '../shot'

// The example walk: open the instance, open the Watt Code runtime panel in the
// right sidebar and check its text. Copy this file to start a walk of your own.
test('the Watt Code runtime panel opens', async ({ page }, testInfo) => {
  // An instance home that has never been opened shows a preview notice once; close it whenever it appears.
  const notice = page.getByRole('dialog', { name: 'Preview Notice' })
  await page.addLocatorHandler(notice, () => notice.getByRole('button', { name: 'Continue' }).click())
  // WATT_CODE_URL carries the login token in its query, so go to it as printed.
  await page.goto(process.env.WATT_CODE_URL!)
  await expect(page.getByRole('button', { name: 'Send message' })).toBeVisible()
  await shot(page, testInfo, '01-home')

  await page.getByRole('button', { name: 'Open right sidebar' }).click()
  await page.getByRole('button', { name: 'Watt Code runtime' }).click()
  await expect(page.getByRole('tab', { name: 'Services' })).toBeVisible()
  await expect(page.getByText('Watt runtime', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'New', exact: true })).toBeVisible()
  await shot(page, testInfo, '02-runtime-panel')
})
