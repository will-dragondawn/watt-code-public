import { expect, test } from '@playwright/test'
import { shot } from '../shot'

// runtime-quick-bind: the recovery list binds a group of sessions in one click,
// the session's own entry point creates, shows and stops its runtime, and the
// panel's manual selection still works. The instance must belong to this branch
// and must have at least one unbound session in the open session's group.
test('the recovery list binds a session and the composer shows it', async ({ page }, testInfo) => {
  test.setTimeout(180_000)
  const notice = page.getByRole('dialog', { name: 'Preview Notice' })
  await page.addLocatorHandler(notice, () => notice.getByRole('button', { name: 'Continue' }).click())
  await page.goto(process.env.WATT_CODE_URL!)

  // Open a session of this home: the recovery list preselects inside its group.
  await page.getByText('Test', { exact: true }).first().click()
  await expect(page.getByRole('button', { name: 'Send message' })).toBeVisible()

  await page.getByRole('button', { name: 'Open right sidebar' }).click()
  await page.getByRole('button', { name: 'Watt Code runtime' }).click()
  // R4/AC-2: opening the recovery list must not create a runtime. The runtime tab is
  // read first, the list opened, then the same set must still be there.
  await page.getByRole('tab', { name: 'Runtime', exact: true }).click()
  const runtimesBeforeList = await page.locator('[data-watt-runtime-row]').evaluateAll(
    (rows: Element[]) => rows.map(row => row.getAttribute('data-watt-runtime-row') ?? '').sort(),
  )
  await page.getByRole('tab', { name: 'Recover', exact: true }).click()
  await expect(page.locator('[data-watt-group-title]').first()).toBeVisible()
  await page.getByRole('tab', { name: 'Runtime', exact: true }).click()
  const runtimesAfterList = await page.locator('[data-watt-runtime-row]').evaluateAll(
    (rows: Element[]) => rows.map(row => row.getAttribute('data-watt-runtime-row') ?? '').sort(),
  )
  expect(runtimesAfterList).toEqual(runtimesBeforeList)
  await page.getByRole('tab', { name: 'Recover', exact: true }).click()

  // The list names its groups above their paths, and shows the session names.
  await expect(page.getByText('Recover sessions')).toBeVisible()
  await expect(page.locator('[data-watt-group-title]').first()).toBeVisible()
  await expect(page.locator('[data-watt-group-title]').first()).toContainText('watt-code')
  await shot(page, testInfo, '01-recover-list')

  // Manual selection makes the button count follow the checked rows.
  // The button selects the current group only, and its number is the total checked:
  // whatever was preselected stays checked, so the expectation adds to it.
  const currentGroup = page.locator('[data-watt-session-group]').first()
  const counted = async (): Promise<{ checked: number, unbound: number }> => currentGroup.getByRole('checkbox').evaluateAll(
    (boxes: HTMLInputElement[]) => ({
      checked: boxes.filter(box => box.checked).length,
      unbound: boxes.filter(box => !box.disabled && !box.checked).length,
    }),
  )
  const beforeSelect = await counted()
  await page.getByRole('button', { name: 'Select unbound' }).first().click()
  const bind = page.getByRole('button', { name: /Create & select \d+/ })
  const expectedChecked = beforeSelect.checked + beforeSelect.unbound
  await expect(bind).toHaveText(`Create & select ${String(expectedChecked)}`)
  expect((await counted()).checked).toBe(expectedChecked)
  await shot(page, testInfo, '02-recover-selected')

  // One submission binds every checked row; each reports its own outcome. The rows
  // are followed by session id, so a row that silently does nothing cannot hide
  // behind another row's result.
  const checked = Number((await bind.innerText()).match(/\d+/)?.[0] ?? '0')
  expect(checked).toBeGreaterThan(0)
  const chosen: string[] = []
  for (const sessionRow of await page.locator('[data-watt-session]').all()) {
    const box = sessionRow.getByRole('checkbox')
    if (await box.count() > 0 && await box.isChecked()) chosen.push(await sessionRow.getAttribute('data-watt-session') ?? '')
  }
  expect(chosen.length).toBe(checked)
  await bind.click()
  await expect(page.getByRole('button', { name: 'Working…' })).toHaveCount(0, { timeout: 60000 })
  const boundIds: string[] = []
  for (const id of chosen) {
    const rowLocator = page.locator(`[data-watt-session="${id}"]`)
    const outcome = page.locator(`[data-watt-session-outcome="${id}"]`)
    await expect(outcome).toBeVisible({ timeout: 30000 })
    const text = (await outcome.innerText()).trim()
    // The binding is read from its own attribute, never from the row text (which
    // contains the outcome itself and would make the comparison circular).
    const marker = rowLocator.locator('[data-watt-session-bound]')
    const binding = await marker.count() > 0 ? await marker.getAttribute('data-watt-session-bound') : null
    if (/^(selected|bound) [0-9a-f]{8}$/.test(text)) {
      expect(binding).not.toBeNull()
      expect(text.split(' ')[1]).toBe((binding ?? '').slice(4, 12))
      boundIds.push(binding ?? '')
      continue
    }
    // This walk never races another window, so a skipped row would be a surprise:
    // the "bound elsewhere" case is proved by the batch unit test instead, where
    // the list is stubbed and the race is exact. A refusal here says why and must
    // not have left a binding behind.
    expect(text).toMatch(/^(skipped: not bindable|BAD_REQUEST|UNREACHABLE|SELECTION_CHANGED)/)
    expect(text.length).toBeGreaterThan(10)
    expect(binding).toBeNull()
  }
  expect(new Set(boundIds).size).toBe(boundIds.length)
  await shot(page, testInfo, '03-batch-result')

  // The session's own entry point: runtime identity plus the unlink button, and no
  // create button - a bound session must not make a second runtime (AC-2).
  await page.getByText('Test', { exact: true }).first().click()
  const row = page.locator('[data-watt-runtime-select]')
  await expect(row).toBeVisible()
  await expect(row).toContainText(/runtime [0-9a-f]{8}/)
  await expect(page.locator('[data-watt-runtime-create]')).toHaveCount(0)
  await shot(page, testInfo, '04-composer-bound')

  // Unlinking asks first; cancelling leaves the binding alone, and so does what was
  // typed: a draft must survive the question.
  const editor = page.locator('[contenteditable="true"], textarea').first()
  await editor.click()
  await editor.type('a draft the question must keep')
  const boundBeforeEdit = (await row.innerText()).trim()
  expect(boundBeforeEdit).toMatch(/runtime [0-9a-f]{8}/)
  let asked: string | null = null
  page.once('dialog', async dialog => { asked = dialog.message(); await dialog.dismiss() })
  await page.locator('[data-watt-runtime-unlink]').click()
  await expect.poll(() => asked).toContain('discarded')
  // The same runtime, not merely "some runtime": a rebind would fail this.
  await expect(row).toHaveText(boundBeforeEdit)
  await expect(editor).toContainText('a draft the question must keep')
  await shot(page, testInfo, '05-unlink-cancel')

  // Confirming stops the runtime: the session is unbound again, offers its own
  // Create & select, locks sending, and keeps the draft.
  page.once('dialog', async dialog => { await dialog.accept() })
  await page.locator('[data-watt-runtime-unlink]').click()
  const create = page.locator('[data-watt-runtime-create="ready"]')
  await expect(create).toBeVisible({ timeout: 30000 })
  await expect(page.getByText('No runtime selected; sending is locked')).toBeVisible()
  await expect(editor).toContainText('a draft the question must keep')
  await shot(page, testInfo, '06-after-confirmed-stop')

  // The panel's own manual selection restores sending for this session too.
  await page.getByRole('tab', { name: 'Runtime', exact: true }).click()
  // An idle runtime to pick: the panel's own New, then that runtime's own Select -
  // located by the id New just added, never by "the first one".
  const idsOf = async (): Promise<string[]> => page.locator('[data-watt-runtime-row]').evaluateAll(
    (rows: Element[]) => rows.map(row => row.getAttribute('data-watt-runtime-row') ?? '').filter(id => id !== ''),
  )
  const beforeIds = await idsOf()
  await page.getByRole('button', { name: 'New', exact: true }).click()
  await expect.poll(async () => (await idsOf()).length, { timeout: 30000 }).toBeGreaterThan(beforeIds.length)
  const added = (await idsOf()).filter(id => !beforeIds.includes(id))
  // Exactly one new runtime: two would make "the new one" ambiguous, and the step
  // could bind - and later stop - a runtime it did not create.
  expect(added).toHaveLength(1)
  const newId = added[0] ?? ''
  expect(newId).not.toBe('')
  const newRow = page.locator(`[data-watt-runtime-row="${newId}"]`)
  await expect(newRow).toHaveCount(1)
  await newRow.getByRole('button', { name: 'Select', exact: true }).click()
  // The composer must now carry exactly that runtime, not merely some runtime.
  await expect(page.getByText('No runtime selected; sending is locked')).toHaveCount(0, { timeout: 30000 })
  await expect(page.locator('[data-watt-runtime-select]')).toContainText(newId.slice(4, 12))
  await page.getByText('Test', { exact: true }).first().click()
  await expect(page.getByText('No runtime selected; sending is locked')).toHaveCount(0, { timeout: 30000 })
  await shot(page, testInfo, '07-panel-select-restores-sending')

  // And the session's own button makes a fresh runtime, keeping what was typed.
  page.once('dialog', async dialog => { await dialog.accept() })
  await page.locator('[data-watt-runtime-unlink]').click()
  await expect(create).toBeVisible({ timeout: 30000 })
  await create.click()
  await expect(page.locator('[data-watt-runtime-select]')).toContainText(/runtime [0-9a-f]{8}/, { timeout: 30000 })
  await expect(editor).toContainText('a draft the question must keep')
  await shot(page, testInfo, '08-composer-after-create')
})
