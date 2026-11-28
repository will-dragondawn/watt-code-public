import { rmSync } from 'node:fs'
import { resolve } from 'node:path'

const OUT = resolve(__dirname, '../../.browser-walk')

/** Remove the previous run's report and screenshots; Playwright clears artifacts/ itself. */
export default function clean(): void {
  rmSync(resolve(OUT, 'results.json'), { force: true })
  rmSync(resolve(OUT, 'shots'), { recursive: true, force: true })
}
