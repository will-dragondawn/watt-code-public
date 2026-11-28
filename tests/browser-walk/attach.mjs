import { readFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from '@playwright/test'

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const PORT_FILE = resolve(ROOT, '.browser-walk/chrome-profile/DevToolsActivePort')
const NOT_OPEN =
  "No Chrome is open for this worktree. Start it with: sh_bg('bash tests/browser-walk/chrome.sh', purpose='browser for exploring')"

/** Connect to the Chrome started by chrome.sh and return its first page.
 *  Reads the port and the browser's WebSocket path from <root>/.browser-walk/chrome-profile/DevToolsActivePort
 *  and connects to exactly that endpoint, retrying for up to 5 s in all (a Chrome that is still starting has no
 *  port file yet, or still has the previous one). Connecting by the path, not the port alone, means a different
 *  Chrome that later took the same port is refused instead of attached to.
 *  Still no file, or nothing answering at that endpoint -> Error (the message names the command that starts Chrome). */
export async function attach() {
  const deadline = Date.now() + 5000
  for (;;) {
    try {
      const [port, path] = (await readFile(PORT_FILE, 'utf8')).split('\n')
      const browser = await chromium.connectOverCDP(`ws://127.0.0.1:${port}${path}`, {
        timeout: Math.max(1, deadline - Date.now()),
      })
      return { browser, page: browser.contexts()[0].pages()[0] }
    } catch {
      if (Date.now() >= deadline) throw new Error(NOT_OPEN)
      await new Promise((done) => setTimeout(done, 100))
    }
  }
}
