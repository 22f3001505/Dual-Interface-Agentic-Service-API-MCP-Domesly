import { expect, test } from '@playwright/test'
import { randomUUID } from 'node:crypto'

// Only scripts/check.sh supplies a token, scoped to its disposable Compose project.
if (process.env.DOMESLY_BROWSER_INTEGRATION === '1') {
  test.use({ timezoneId: 'Asia/Kolkata' })

  test('REST booking and confirmed agent cancellation share one PostgreSQL history', async ({ page }) => {
    test.setTimeout(60_000)
    const token = process.env.DOMESLY_BROWSER_TOKEN
    if (!token || !process.env.COMPOSE_PROJECT_NAME?.startsWith('domesly-check-'))
      throw new Error('Use scripts/check.sh with a disposable project.')
    const title = 'Browser review ' + randomUUID().slice(0, 8)
    await page.goto('/app/')
    await page.getByLabel('Account and connections').click()
    await page.getByLabel('Connect to the live API').fill(token)
    await page.getByRole('button', { name: 'Connect', exact: true }).click()
    await expect(page.getByText('Live account', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: /^New meeting/ }).click()
    const dialog = page.getByRole('dialog')
    await dialog.getByLabel('Meeting title').fill(title)
    await dialog.getByLabel('Date', { exact: true }).fill('2038-06-15')
    await dialog.getByLabel('Start time').fill('10:30')
    await dialog.getByRole('button', { name: 'Priya', exact: true }).click()
    await dialog.getByRole('button', { name: 'Check availability' }).click()
    await expect(dialog.getByRole('status')).toHaveText('Everyone is free')
    const booking = page.waitForResponse(
      (r) => r.url().endsWith('/api/v1/appointments') && r.request().method() === 'POST',
    )
    await dialog.getByRole('button', { name: 'Create meeting' }).click()
    const created = await booking
    expect(created.status()).toBe(201)
    const { id } = await created.json()
    const block = page.getByRole('button', { name: new RegExp(title) })
    await expect(block).toBeVisible()

    const assistant = page.getByRole('complementary', { name: 'Scheduling assistant' })
    const ask = async (message: string) => {
      const input = assistant.getByLabel('Ask Domesly')
      await input.fill(message)
      await input.press('Enter')
      await expect(assistant.getByRole('button', { name: 'New conversation' })).toBeEnabled()
    }
    await ask('Show ' + id + '.')
    await expect(assistant.locator('.answer').last()).toContainText(title)
    await ask('Cancel it.')
    const confirm = assistant.getByRole('button', { name: 'Confirm', exact: true })
    await expect(confirm).toBeVisible()
    await expect(assistant.locator('.answer p').last()).toContainText('Confirm or decline within 5 minutes.')
    await expect(assistant).not.toContainText('proposal_id')
    await expect(block).toBeVisible()
    await ask('Decline')
    await expect(assistant.locator('.answer p').last()).toContainText("won't make that change")
    await expect(block).toBeVisible()
    await ask('Show ' + id + '.')
    await ask('Cancel it.')
    await expect(confirm).toBeVisible()
    await ask('Yes please!')
    await expect(block).toHaveCount(0)
    await assistant.getByRole('button', { name: 'View meeting' }).click()
    await expect(dialog).toContainText(title)
    await expect(dialog).toContainText(/cancelled/i)
    await page.keyboard.press('Escape')
    await page.getByRole('button', { name: 'Activity', exact: true }).click()
    await expect(page.getByRole('main')).toContainText('committed')
    const history = await page.request.get('/api/v1/appointments/' + id + '/history', {
      headers: { Authorization: 'Bearer ' + token },
    })
    expect(history.ok()).toBe(true)
    expect((await history.json()).events).toMatchObject([
      { tool: 'cancel_appointment', version: 2 },
      { tool: 'book_appointment', version: 1 },
    ])
    const persisted = await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]))
    expect([token, id, title].some((value) => persisted.includes(value))).toBe(false)
  })
}
