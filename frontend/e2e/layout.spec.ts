import { expect, test } from '@playwright/test'

test.use({ timezoneId: 'Asia/Kolkata' })
test.beforeEach(async ({ page }) => {
  await page.clock.setFixedTime(new Date('2030-03-04T08:00:00+05:30'))
  await page.goto('/app/')
})

test('phone drawers keep keyboard focus and return it on Escape', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 568 })
  await expect(page.getByLabel('Calendar view')).toHaveValue('Day')
  for (const panel of ['sidebar', 'assistant']) {
    const open = page.getByLabel('Open ' + panel, { exact: true })
    await open.click()
    await expect(page.getByLabel('Close ' + panel, { exact: true })).toBeFocused()
    await expect(page.locator('main')).toHaveJSProperty('inert', true)
    await page.locator('main .today').evaluate((button) => (button as HTMLButtonElement).focus())
    await expect(page.getByLabel('Close ' + panel, { exact: true })).toBeFocused()
    await page.keyboard.press('c')
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await page.keyboard.press('Escape')
    await expect(open).toBeFocused()
    await expect(page.getByRole('main')).toBeVisible()
  }
})

test('a partially filled hour opens at the remaining free half hour', async ({ page }) => {
  await expect(page.getByLabel('Create meeting Monday 9AM', { exact: true })).toHaveCount(0)
  await page.getByLabel('Create meeting Friday 10:30AM', { exact: true }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByLabel('Start time')).toHaveValue('10:30')
  await expect(dialog.getByLabel('Date', { exact: true })).toHaveValue('2030-03-08')
})

test('a late five-minute meeting with a long title stays visible across layouts', async ({ page }) => {
  const title = 'Planning'.repeat(20)
  await page.getByRole('button', { name: /^New meeting/ }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Meeting title').fill(title)
  await dialog.getByLabel('Start time').fill('23:55')
  await dialog.getByLabel('Duration').fill('5')
  await dialog.getByRole('button', { name: 'Create meeting' }).click()
  const block = page.getByRole('button', { name: new RegExp(title) })
  await expect(block).toBeInViewport({ ratio: 0.95 })
  for (const width of [1280, 820, 360, 320]) {
    await page.setViewportSize({ width, height: 720 })
    await block.click()
    await expect(dialog).toContainText(title)
    expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
    await expect(page.locator('.top')).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
  }
})

test('a phone assistant booking opens the right day and shows current details after cancellation', async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 780 })
  const chat = page.getByLabel('Open assistant')
  await chat.click()
  await page.getByRole('button', { name: 'Book a meeting' }).click()
  await page.getByRole('button', { name: 'Confirm', exact: true }).click()
  const link = page.getByRole('button', { name: 'View meeting' })
  await link.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText('Meeting with Priya')
  await expect(page.getByRole('heading', { name: 'Mar 5, 2030' })).toBeVisible()
  await page.keyboard.press('Escape')
  await chat.click()
  const prompt = page.getByLabel('Ask Domesly')
  await prompt.fill('Cancel it')
  await prompt.press('Enter')
  await page.getByRole('button', { name: 'Confirm', exact: true }).click()
  await expect(link).toHaveCount(2)
  await link.first().click()
  await expect(dialog).toContainText(/cancelled/i)
})
