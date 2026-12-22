import { expect, test, type Page, type Route } from '@playwright/test'

const users = ['Alice', 'Rahul', 'Priya'].map((name) => ({ id: name, name, timezone: 'UTC' }))
const token = 'opaque-test-token'

async function connect(page: Page) {
  await page.getByLabel('Account and connections').click()
  await page.getByLabel('Connect to the live API').fill(token)
  await page.getByRole('button', { name: 'Connect', exact: true }).click()
}

test.use({ timezoneId: 'Asia/Kolkata' })
test.beforeEach(async ({ page }) => {
  await page.clock.setFixedTime(new Date('2030-03-04T08:00:00+05:30'))
  await page.goto('/app/')
})

test(
  'assistant requires the matching proposal and shows the resulting steps',
  { tag: '@public' },
  async ({ page }) => {
    const assistant = page.getByRole('complementary', { name: 'Scheduling assistant' })
    await assistant.getByRole('button', { name: 'Book a meeting' }).click()
    const confirm = assistant.getByRole('button', { name: 'Confirm' })
    await expect(confirm).toBeVisible()
    const appointment = page.getByRole('button', { name: /^Meeting with Priya,/ })
    await expect(appointment).toHaveCount(0)
    await confirm.click()
    await expect(appointment).toBeInViewport()
    const prompt = page.getByLabel('Ask Domesly')
    await prompt.fill('Move it to tomorrow at 5 PM')
    await prompt.press('Enter')
    await expect(assistant.locator('.answer p').last()).toContainText('Tue, Mar 5 • 5:00 PM')
    await expect(appointment).toHaveAccessibleName(/10 – 10:30 AM/)
    await confirm.click()
    await expect(appointment).toHaveAccessibleName(/5 – 5:30 PM/)
    await expect(appointment).toBeInViewport()
    await prompt.fill('Cancel it')
    await prompt.press('Enter')
    await assistant.getByRole('button', { name: 'Decline' }).click()
    await expect(assistant.locator('.answer p').last()).toHaveText('No changes made.')
    await expect(appointment).toBeVisible()
    await prompt.fill('Cancel it')
    await prompt.press('Enter')
    await confirm.click()
    await expect(appointment).toHaveCount(0)
    await page.getByRole('button', { name: 'Activity', exact: true }).click()
    await expect(page.getByRole('main')).toContainText('committed')
    await page.getByRole('button', { name: 'Meetings', exact: true }).click()
    await page.getByLabel('Meeting status').selectOption('Cancelled')
    await expect(page.getByRole('main')).toContainText('Meeting with Priya')
  },
)

test(
  'a demo booking in another tab updates the calendar and invalidates a conflicting preview',
  { tag: '@public' },
  async ({ page, context }) => {
    const other = await context.newPage()
    await other.clock.setFixedTime(new Date('2030-03-04T08:00:00+05:30'))
    await other.goto('/app/')
    for (const tab of [page, other]) {
      await tab.getByRole('button', { name: 'Book a meeting' }).click()
      await expect(tab.getByRole('button', { name: 'Confirm' })).toBeVisible()
    }
    await page.getByRole('button', { name: 'Confirm' }).click()
    const appointment = other.getByRole('button', { name: /^Meeting with Priya,/ })
    await expect(appointment).toBeVisible()
    await other.getByRole('button', { name: 'Confirm' }).click()
    await expect(other.locator('.answer p').last()).toHaveText('That time is already booked.')
    await other.reload()
    await expect(appointment).toHaveCount(1)
  },
)

test('theme, calendar filters, sidebar dates and navigation', { tag: '@public' }, async ({ page }) => {
  await page.getByRole('button', { name: 'Switch to dark mode' }).click()
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(0, 0, 0)')
  await page.reload()
  await expect(page.getByRole('button', { name: 'Switch to light mode' })).toBeVisible()
  const appointments = page.getByRole('region', { name: 'Schedule' })
  await expect(appointments.getByText('Design review')).toBeVisible()
  await page.getByText('My meetings', { exact: true }).click()
  await expect(appointments.getByText('Design review')).toHaveCount(0)
  await page.getByText('My meetings', { exact: true }).click()
  await page.getByLabel('Calendar view').selectOption('Month')
  await page.getByRole('button', { name: 'Show March 5th' }).click()
  await expect(page.getByLabel('Calendar view')).toHaveValue('Day')
  await page.getByRole('button', { name: 'Next period' }).click()
  await expect(page.getByRole('heading', { name: 'Mar 6, 2030' })).toBeVisible()
  await page.getByText('Today', { exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Mar 4, 2030' })).toBeVisible()
})

test('live mode stays separate and never submits a booking by shortcut', async ({ page }) => {
  const sent: string[] = []
  await page.route('**/api/v1/**', async (route) => {
    const request = route.request()
    expect(request.headers().authorization).toBe('Bearer ' + token)
    sent.push(request.method())
    if (request.url().endsWith('/workspace')) return route.fulfill({ json: { me: users[0], users } })
    return route.fulfill({ json: { appointments: [], next_cursor: null } })
  })
  await connect(page)
  await expect(page.getByText('Live account')).toBeVisible()
  await page.getByText('Book a meeting', { exact: true }).click()
  await expect(page.getByLabel('Ask Domesly')).toHaveValue(/Book a meeting with Priya/)
  expect(sent).toEqual(['GET', 'GET'])
  expect(await page.evaluate(() => JSON.stringify([sessionStorage, localStorage]))).not.toContain(token)
  await page.reload()
  await expect(page.getByText('Demo workspace')).toBeVisible()
})

test('closing an unfinished connection cancels login and keeps the demo isolated', async ({ page }) => {
  const workspace = '**/api/v1/workspace'
  const failed = page.waitForEvent('requestfailed', (request) => request.url().endsWith('/workspace'))
  const pending = page.waitForRequest(workspace)
  await page.route(workspace, async (route) => {
    await failed
    await route.fulfill({ json: { me: users[1], users } })
  })
  await connect(page)
  await pending
  await page.keyboard.press('Escape')
  await failed
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.getByText('Demo workspace')).toBeVisible()
})

test('live mode and refresh stay visible on small screens', async ({ page }) => {
  let reads = 0
  await page.route('**/api/v1/workspace', (route) => route.fulfill({ json: { me: users[2], users } }))
  await page.route('**/api/v1/appointments?*', (route) => {
    reads++
    return route.fulfill({ json: { appointments: [], next_cursor: null } })
  })
  await connect(page)
  await expect(page.getByText('Live account')).toBeVisible()
  await page.getByText('Book a meeting', { exact: true }).click()
  await expect(page.getByLabel('Ask Domesly')).toHaveValue(/Book a meeting with Alice/)
  for (const width of [820, 360, 320]) {
    await page.setViewportSize({ width, height: 760 })
    await expect(page.getByText('Live', { exact: true })).toBeVisible()
    await expect(page.getByLabel('Refresh meetings')).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
  }
  await page.getByLabel('Refresh meetings').click()
  await expect.poll(() => reads).toBe(2)
})

test('only the latest failed turn may retry and it reuses its original key', async ({ page }) => {
  const sent: { message: string; key: string }[] = []
  await page.route('**/api/v1/workspace', (route) => route.fulfill({ json: { me: users[1], users } }))
  await page.route('**/api/v1/appointments?*', (route) =>
    route.fulfill({ json: { appointments: [], next_cursor: null } }),
  )
  await page.route('**/conversations', (route) => route.fulfill({ json: { id: 'chat' } }))
  await page.route('**/chat/runs', (route) =>
    route.fulfill({
      json: sent.map((_, index) => ({
        turn_id: String(index + 1),
        step: 1,
        event: { tool: 'agent', status: 'completed' },
      })),
    }),
  )
  await page.route('**/chat/messages', (route) => {
    const request = route.request()
    sent.push({ message: request.postDataJSON().message, key: request.headers()['idempotency-key'] })
    if (sent.length === 2 || sent.length === 4) return route.fulfill({ status: 429, json: {} })
    return route.fulfill({ json: { reply: 'OK', turn_id: String(sent.length), status: 'completed' } })
  })
  await connect(page)
  await expect(page.getByText('Live account')).toBeVisible()
  await expect(page.getByText('Check availability')).toHaveAttribute('title', /Is Alice free/)
  const retry = page.getByRole('button', { name: 'Retry', exact: true })
  const ask = async (message: string) => {
    const prompt = page.getByLabel('Ask Domesly')
    await prompt.fill(message)
    await prompt.press('Enter')
    await expect(page.getByRole('button', { name: 'New conversation' })).toBeEnabled()
  }
  await ask('Show Alpha')
  await ask('Move it to 3 PM')
  await expect(retry).toBeVisible()
  await ask('Show Beta')
  await expect(retry).toHaveCount(0)
  await ask('Move it to 3 PM')
  await retry.click()
  await expect(page.locator('.answer')).toHaveCount(3)
  await expect(page.locator('.answer summary')).toHaveCount(3)
  await expect(retry).toHaveCount(0)
  expect(sent).toHaveLength(5)
  expect(sent[1].key).toBeTruthy()
  expect(sent[3].key).not.toBe(sent[1].key)
  expect(sent[4]).toEqual(sent[3])
})

test(
  'phone navigation, assistant drawer, and partner simulator',
  { tag: '@public' },
  async ({ page }, testInfo) => {
    await page.setViewportSize({ width: 360, height: 760 })
    await expect(page.getByLabel('Calendar view')).toHaveValue('Day')
    await page.getByLabel('Calendar view').selectOption('Week')
    await expect(page.getByRole('region', { name: 'Weekly agenda' })).toContainText('Team sync')
    await page.getByRole('button', { name: 'Open Monday 4 March' }).click()
    await expect(page.getByLabel('Calendar view')).toHaveValue('Day')
    await page.getByLabel('Open assistant').click()
    await page.getByRole('button', { name: 'Show today’s schedule' }).click()
    await expect(page.locator('.answer')).toContainText('Team sync')
    await page.getByLabel('Close assistant').click()
    if (testInfo.project.name !== 'public-workspace')
      await page.route('**/demo/integrations', (route) =>
        route.fulfill({
          json: {
            verified: true,
            webhook: { accepted: 202, tampered: 401, duplicate: 200 },
            partner_http: [401, 429, 503, 503, 200],
            retry_after_respected: true,
            token_grants: 2,
            before_redrive: 'dead',
            after_redrive: 'delivered',
            delivered_events: 1,
          },
        }),
      )
    await page.getByRole('button', { name: 'Integrations' }).click()
    await page.getByText('Run integration test').click()
    await expect(page.getByText('All checks passed')).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360)
  },
)

test(
  'warns before replacing damaged browser data and recovers after an explicit reset',
  { tag: '@public' },
  async ({ page }) => {
    const broken = '{"broken":'
    await page.evaluate((value) => localStorage.setItem('domesly.demo.v1', value), broken)
    await page.reload()
    const warning = page.getByText(/Saved demo data is damaged/)
    await expect(warning).toBeVisible()
    expect(await page.evaluate(() => localStorage.getItem('domesly.demo.v1'))).toBe(broken)
    await page.getByLabel('Account and connections').click()
    await page.getByRole('button', { name: 'Reset demo calendar' }).click()
    await page.getByRole('button', { name: 'Reset demo', exact: true }).click()
    await expect(warning).toHaveCount(0)
    await expect(page.getByText('Design review')).toBeVisible()
  },
)

test(
  'assistant reveals a new meeting across the weekend and month boundary',
  { tag: '@public' },
  async ({ page }) => {
    await page.clock.setFixedTime(new Date('2030-05-31T08:00:00+05:30'))
    await page.reload()
    await page.getByRole('button', { name: 'Book a meeting' }).click()
    await page.getByRole('button', { name: 'Confirm' }).click()
    await expect(page.getByRole('button', { name: /^Meeting with Priya,/ })).toBeInViewport()
    await expect(page.getByLabel('Calendar view')).toHaveValue('Week')
    await expect(page.getByRole('button', { name: 'Open Saturday 1 June' })).toBeVisible()
  },
)

test(
  'next meeting spans multiple dates and accepts typed decisions',
  { tag: '@public' },
  async ({ page }) => {
    await page.clock.setFixedTime(new Date('2030-03-04T20:30:00+05:30'))
    await page.reload()
    const prompt = page.getByLabel('Ask Domesly')
    const last = page.locator('.answer p').last()
    async function ask(text: string) {
      await prompt.fill(text)
      await prompt.press('Enter')
      await expect(page.getByLabel('New conversation')).toBeEnabled()
    }
    await page.getByRole('button', { name: 'Book a meeting' }).click()
    await expect(page.getByRole('button', { name: 'Confirm' })).toBeVisible()
    await ask('Yes please!')
    await expect(last).toContainText('Booked')
    await ask('What’s my next meeting?')
    await expect(last).toContainText('Meeting with Priya')
    await expect(last).not.toContainText('Design review')
    await ask('Cancel it')
    await ask('Decline')
    await expect(last).toContainText('No changes made.')
    await ask('Show my upcoming meetings')
    await expect(last).toContainText('Meeting with Priya')
    await expect(last).toContainText('Design review')
  },
)

async function mockEmptyCalendar(page: Page) {
  let reads = 0
  await page.route('**/api/v1/workspace', (route) => route.fulfill({ json: { me: users[0], users } }))
  await page.route('**/api/v1/appointments?*', (route) => {
    reads++
    return route.fulfill({ json: { appointments: [], next_cursor: null } })
  })
  await page.route('**/conversations', (route) => route.fulfill({ json: { id: 'chat' } }))
  return () => reads
}

test('read-only agent turns leave the loaded calendar intact', async ({ page }) => {
  const calendarReads = await mockEmptyCalendar(page)
  await page.route('**/chat/runs', (route) =>
    route.fulfill({
      json: [{ turn_id: 'first', step: 1, event: { status: 'ok', tool: 'list_appointments' } }],
    }),
  )
  await page.route('**/chat/messages', (route) =>
    route.fulfill({ json: { reply: 'No matching meetings.', turn_id: 'first', status: 'completed' } }),
  )
  await connect(page)
  await expect.poll(calendarReads).toBe(1)
  await page.getByRole('button', { name: 'Show today’s schedule' }).click()
  await expect(page.locator('summary')).toHaveText('1 agent step')
  await page.getByRole('button', { name: 'Refresh meetings' }).click()
  await expect.poll(calendarReads).toBe(2)
})

test('live meeting history fetches the next page only when requested', async ({ page }) => {
  const appointment = {
    id: 'fixture',
    organizer_id: 'Alice',
    title: 'Calendar review',
    timezone: 'Asia/Kolkata',
    status: 'scheduled',
    version: 3,
    start_at: '2030-03-04T10:00:00+05:30',
    end_at: '2030-03-04T10:30:00+05:30',
    members: [{ id: 'Alice', name: 'Alice', role: 'organizer' }],
  }
  const event = (version: number) => ({
    actor_id: 'Alice',
    created_at: '2030-03-03T10:00:00Z',
    version,
    tool: version === 1 ? 'book_appointment' : 'reschedule_appointment',
    changes: {},
  })
  const pages: (string | null)[] = []
  await page.route('**/api/v1/workspace', (route) => route.fulfill({ json: { me: users[0], users } }))
  await page.route('**/api/v1/appointments?*', (route) =>
    route.fulfill({ json: { appointments: [appointment], next_cursor: null } }),
  )
  await page.route('**/fixture/history*', (route) => {
    const before = new URL(route.request().url()).searchParams.get('before_version')
    pages.push(before)
    return route.fulfill({
      json: before
        ? { events: [event(1)], next_before_version: null }
        : { events: [event(3), event(2)], next_before_version: 2 },
    })
  })
  await connect(page)
  await page.getByRole('button', { name: /^Calendar review,/ }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('button', { name: 'Meeting history' }).click()
  const more = dialog.getByRole('button', { name: 'Load older changes' })
  await expect(more).toBeVisible()
  expect(pages).toEqual([null])
  await more.click()
  await expect(dialog.getByText('Meeting created')).toBeVisible()
  await expect(dialog.locator('li .md-version')).toHaveText(['v3', 'v2', 'v1'])
  await expect(more).toHaveCount(0)
  expect(pages).toEqual([null, '2'])
})

test('a slow activity log cannot block the calendar after a confirmed change', async ({ page }) => {
  const calendarReads = await mockEmptyCalendar(page)
  const pending: Route[] = []
  await page.route('**/chat/runs', (route) => {
    pending.push(route)
  })
  await page.route('**/chat/messages', (route) =>
    route.fulfill({
      json: route.request().postDataJSON().proposal_id
        ? { status: 'completed', turn_id: 'approved', reply: 'Meeting booked' }
        : { status: 'completed', turn_id: 'preview', reply: 'Book?', proposal_id: 'first' },
    }),
  )
  await connect(page)
  await expect.poll(calendarReads).toBe(1)
  const input = page.getByLabel('Ask Domesly')
  await input.fill('Book a meeting tomorrow at 10 AM')
  await input.press('Enter')
  await page.getByRole('button', { name: 'Confirm' }).click()
  await expect(page.locator('.answer p').last()).toHaveText('Meeting booked')
  try {
    await expect.poll(calendarReads, { timeout: 1200 }).toBe(2)
    await expect.poll(() => pending.length).toBe(2)
  } finally {
    // Release both intercepted activity requests before the browser removes the routes.
    await Promise.all(pending.map((route) => route.fulfill({ json: [] })))
  }
})
