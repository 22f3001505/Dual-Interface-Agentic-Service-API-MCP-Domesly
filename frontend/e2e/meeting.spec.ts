import { expect, test } from '@playwright/test'

const layouts = {
  desktop: { width: 1440, height: 940 },
  mobile: { width: 390, height: 840 },
}

test.describe('Local wall time', () => {
  test.use({ timezoneId: 'America/New_York' })

  test('rejects a missing hour and a repeated hour before checking availability', async ({ page }) => {
    await page.clock.setFixedTime(new Date('2030-03-04T08:00:00-05:00'))
    await page.goto('/app/')
    await page
      .getByRole('complementary', { name: 'Calendar sidebar' })
      .getByRole('button', { name: /^New meeting/ })
      .click()
    const dialog = page.getByRole('dialog')
    const check = async (day: string, start: string) => {
      await dialog.getByLabel('Date', { exact: true }).fill(day)
      await dialog.getByLabel('Start time').fill(start)
      await dialog.getByRole('button', { name: 'Check availability' }).click()
    }
    await check('2030-03-10', '02:30')
    await expect(dialog.getByRole('alert')).toContainText('valid date and time')
    await check('2030-11-03', '01:30')
    await expect(dialog.getByRole('alert')).toContainText('occurs twice')
    await check('2030-11-03', '02:30')
    await expect(dialog.getByRole('status')).toHaveText('Everyone is free')
  })
})

for (const [layout, viewport] of Object.entries(layouts)) {
  test.describe(layout + ' meeting lifecycle', () => {
    const mobile = layout === 'mobile'
    test.use({ viewport, hasTouch: mobile, isMobile: mobile, timezoneId: 'Asia/Kolkata' })

    test('book, change guests, move and cancel with persistent history', async ({ page }) => {
      // Fix the browser to Monday morning so the same demo week runs on every CI host.
      await page.clock.setFixedTime(new Date('2030-03-04T08:00:00+05:30'))
      await page.goto('/app/')
      const dialog = page.getByRole('dialog')
      const action = (name: string) => dialog.getByRole('button', { name, exact: true })
      const meeting = page
        .getByRole('region', { name: 'Schedule' })
        .getByRole('button', { name: /^Milestone review,/ })
      const openForm = async (title: string) => {
        const launcher = mobile
          ? page.getByRole('button', { name: 'New meeting', exact: true })
          : page
              .getByRole('complementary', { name: 'Calendar sidebar' })
              .getByRole('button', { name: /^New meeting/ })
        await launcher.click()
        await dialog.getByLabel('Meeting title').fill(title)
        await dialog.getByLabel('Date', { exact: true }).fill('2030-03-05')
        await dialog.getByLabel('Start time').fill('12:00')
        await dialog.getByLabel('Duration').fill('60')
        await action('Priya').click()
        await action('Check availability').click()
      }

      await openForm('Milestone review')
      await expect(dialog.getByRole('status')).toHaveText('Everyone is free')
      await action('Create meeting').click()
      await expect(meeting).toBeVisible()

      await openForm('Conflicting meeting')
      await expect(dialog.getByRole('status')).toHaveText('Time unavailable')
      await action('Create meeting').click()
      await expect(dialog.getByRole('alert')).toContainText('already booked')
      await page.keyboard.press('Escape')
      await expect(dialog).toHaveCount(0)

      await meeting.click()
      await action('Manage guests').click()
      await dialog.getByLabel('Priya attendance').selectOption('optional')
      await action('Add Rahul').click()
      await action('Remove Rahul').click()
      await action('Remove').click()
      await action('Done').click()
      await expect(dialog.getByText(/^optional$/i)).toBeVisible()
      await expect(dialog.getByText('Rahul', { exact: true })).toHaveCount(0)

      await action('Reschedule').click()
      await dialog.getByLabel('Start time').fill('15:00')
      await action('Save changes').click()
      await meeting.click()
      await expect(dialog.getByText('3:00 PM – 4:00 PM')).toBeVisible()
      await action('Cancel meeting').click()
      await action('Keep meeting').click()
      await action('Cancel meeting').click()
      await expect(dialog.getByRole('heading')).toHaveText('Cancel meeting?')
      await action('Cancel meeting').click()
      await expect(meeting).toHaveCount(0)

      // The demo calendar hides cancellations. Verify the saved record via the list.
      await page.reload()
      await page.getByRole('button', { name: 'Meetings', exact: true }).click()
      await page.getByLabel('Meeting status').selectOption('Cancelled')
      await page.getByRole('button', { name: /Milestone review/ }).click()
      await expect(action('Reschedule')).toHaveCount(0)
      await action('Meeting history').click()
      await expect(dialog.getByRole('listitem')).toHaveCount(6)
      await expect(dialog.getByRole('listitem')).toContainText([
        'Meeting cancelled',
        'Meeting rescheduled',
        'Guest removed · Rahul',
        'Guest added · Rahul',
        'Guest role updated · Priya',
        'Meeting created',
      ])
    })
  })
}

test.describe('Clock changes on the timeline', () => {
  test.use({ timezoneId: 'America/New_York', viewport: { width: 390, height: 844 } })
  test('labels missing and repeated hours and preserves elapsed duration', async ({ page }) => {
    await page.clock.setFixedTime(new Date('2030-03-10T00:05:00-05:00'))
    await page.goto('/app/')
    const grid = page.getByRole('region', { name: 'Schedule' })
    await expect(grid.getByText('Clock change')).toHaveCount(1)
    await expect(grid.getByLabel('Create meeting Sunday 2AM', { exact: true })).toHaveCount(0)
    await expect(grid.getByLabel('Create meeting Sunday 3AM', { exact: true })).toHaveCount(1)
    await page.getByRole('button', { name: 'New meeting', exact: true }).click()
    const dialog = page.getByRole('dialog')
    await dialog.getByLabel('Meeting title').fill('Autumn shift')
    await dialog.getByLabel('Date', { exact: true }).fill('2030-11-03')
    await dialog.getByLabel('Start time').fill('00:45')
    await dialog.getByLabel('Duration').fill('90')
    await dialog.getByRole('button', { name: 'Create meeting' }).click()
    const meeting = grid.getByRole('button', { name: /Autumn shift/ })
    await expect(meeting).toBeInViewport()
    await expect(meeting).toHaveAccessibleName(/12:45 AM -04:00.*1:15 AM -05:00/)
    await expect(grid.getByLabel('Create meeting Sunday 1AM', { exact: true })).toHaveCount(0)
  })
})
