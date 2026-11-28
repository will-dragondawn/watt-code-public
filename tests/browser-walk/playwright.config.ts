import { resolve } from 'node:path'
import { defineConfig } from '@playwright/test'

const OUT = resolve(__dirname, '../../.browser-walk')
const VIEWPORT = { width: 1280, height: 720 }

if (!process.env.WATT_CODE_URL) {
  throw new Error(
    'Set WATT_CODE_URL to the address the instance printed when it started, e.g. WATT_CODE_URL=http://127.0.0.1:<port>',
  )
}

export default defineConfig({
  testDir: './walks',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  globalSetup: './clean.ts',
  reporter: [['line'], ['json', { outputFile: resolve(OUT, 'results.json') }]],
  outputDir: resolve(OUT, 'artifacts'),
  use: {
    channel: 'chrome',
    baseURL: process.env.WATT_CODE_URL,
    viewport: VIEWPORT,
    // Playwright's default scales the video down to fit 800x800; record at the viewport's own size.
    video: { mode: 'on', size: VIEWPORT },
    trace: 'on',
    screenshot: 'off', // shots are explicit: shot(page, testInfo, name)
  },
})
