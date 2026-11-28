import { basename, resolve } from 'node:path'
import type { Page, TestInfo } from '@playwright/test'

const ROOT = resolve(__dirname, '../..')

/** Save a full-page screenshot to <root>/.browser-walk/shots/<walk>/<name>.png and attach it to the report.
 *  <walk> is the spec file's base name; name must match /^\d\d-[a-z0-9-]+$/, anything else throws. */
export async function shot(page: Page, testInfo: TestInfo, name: string): Promise<void> {
  if (!/^\d\d-[a-z0-9-]+$/.test(name)) {
    throw new Error(`shot name must look like 01-panel-open, got ${JSON.stringify(name)}`)
  }
  const walk = basename(testInfo.file, '.spec.ts')
  const path = resolve(ROOT, '.browser-walk/shots', walk, `${name}.png`)
  await page.screenshot({ path, fullPage: true })
  await testInfo.attach(name, { path, contentType: 'image/png' })
}
