import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { shot } from '../shot'

// image-context AC-6, with a real model. IMAGE_CONTEXT_DIR is a directory
// holding the files the steps name (shot-one.png, shot-two.jpg, notes.txt).
const DIR = process.env.IMAGE_CONTEXT_DIR ?? ''

async function send(page: Page, text: string): Promise<void> {
  // The composer is the page's editable text box (the sidebar's search box is an input).
  const box = page.locator('[contenteditable="true"][role="textbox"]')
  await box.click({ timeout: 15_000 })
  await page.keyboard.insertText(text)
  // On a fresh page sending is locked until the session's runtime is selected, and a click
  // before that does nothing: click until the box is empty.
  await expect(async () => {
    await page.getByRole('button', { name: 'Send message' }).click({ timeout: 2_000 })
    await expect(box).toHaveText('', { timeout: 2_000 })
  }).toPass({ timeout: 60_000 })
}

/** Open every collapsed step group and every execute_code row on the page. */
async function openRows(page: Page): Promise<void> {
  for (const name of [/^Completed in/, /^Called tools/, /^Tool call · execute_code/]) {
    for (const button of await page.getByRole('button', { name }).all()) {
      if (await button.getAttribute('aria-expanded') !== 'true') await button.click()
    }
  }
}

test('a real model sees image files and the row shows them', async ({ page }, testInfo) => {
  test.setTimeout(600_000)
  const notice = page.getByRole('dialog', { name: 'Preview Notice' })
  await page.addLocatorHandler(notice, () => notice.getByRole('button', { name: 'Continue' }).click())
  await page.goto(process.env.WATT_CODE_URL!)
  await expect(page.getByRole('button', { name: 'Send message' })).toBeVisible()

  // Step 1: text and images in call order; thumbnails in the row; the original on click.
  await send(page, [
    'Run exactly this code with execute_code, once, without changing it. Then tell me what text is written in each image.',
    '```python',
    'show_to_llm("first", size=200)',
    `image_to_llm("${DIR}/shot-one.png")`,
    'show_to_llm("second", size=200)',
    `image_to_llm("${DIR}/shot-two.jpg")`,
    '```',
  ].join('\n'))
  await expect(page.getByText('PELICAN-4172').last()).toBeVisible({ timeout: 180_000 })
  await expect(page.getByText('QUARTZ-9053').last()).toBeVisible()
  await expect(page.getByRole('button', { name: /^Completed in/ })).toBeVisible({ timeout: 60_000 })
  await shot(page, testInfo, '01-answer')
  await openRows(page)
  await expect(page.getByText('🔵 [INFO] first', { exact: true })).toBeVisible()
  await expect(page.getByText('🔵 [INFO] second', { exact: true })).toBeVisible()
  const thumbnails = page.getByRole('img', { name: /shot-(one\.png|two\.jpg)/ })
  await expect(thumbnails).toHaveCount(2)
  await shot(page, testInfo, '02-row-with-thumbnails')
  await page.getByRole('button', { name: /shot-one\.png/ }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await shot(page, testInfo, '03-original-opened')
  await page.keyboard.press('Escape')

  // Step 2: an image that is not shown is one line of text; a path error is caught.
  await send(page, [
    'Run exactly this code with execute_code, once, without changing it. Then quote its output verbatim.',
    '```python',
    `image_to_llm("${DIR}/notes.txt")`,
    'try:',
    `    image_to_llm("${DIR}/nope.png")`,
    'except FileNotFoundError as error:',
    '    show_to_llm(f"caught: {error}", size=300)',
    '```',
  ].join('\n'))
  await expect(page.getByRole('button', { name: /^Completed in/ })).toHaveCount(2, { timeout: 180_000 })
  await openRows(page)
  await expect(page.getByText(`[image not shown: ${DIR}/notes.txt: not an accepted image file name (png, jpeg, webp, gif)]\n🔵 [INFO] caught: ${DIR}/nope.png does not exist`, { exact: true }).first()).toBeVisible() // the row's text; the model's quote of it may match too
  await shot(page, testInfo, '04-not-shown-line')

  // Step 3: asked without naming the function, the model shows itself the image.
  await send(page, `There is an image at ${DIR}/mystery.png. What does it say?`)
  await expect(page.getByText('MARBLE-6608').last()).toBeVisible({ timeout: 180_000 })
  await expect(page.getByRole('button', { name: /^Completed in/ })).toHaveCount(3, { timeout: 60_000 })
  await openRows(page)
  await expect(page.getByRole('img', { name: /mystery\.png/ })).toBeVisible()
  await shot(page, testInfo, '05-free-task')
})
