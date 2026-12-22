import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest'
import { connect } from './service'
import { demo } from './sandbox'
import type { Meeting } from './types'

const users = ['Alice', 'Rahul', 'Priya', 'Sam'].map((name) => ({ id: name, name, timezone: 'UTC' }))
const input = {
  title: 'Planning',
  start_at: '2030-01-03T15:00:00Z',
  end_at: '2030-01-03T16:00:00Z',
  member_ids: ['Rahul'],
  timezone: 'UTC',
}
const fixture: Meeting = {
  ...input,
  id: 'fixture',
  version: 1,
  status: 'scheduled',
  organizer_id: 'Alice',
  members: [
    { ...users[0], role: 'organizer' },
    { ...users[1], role: 'required' },
  ],
}
const from = new Date('2029-12-31')
const to = new Date('2030-01-10')

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('browser demo', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2030, 0, 1, 8))
    const data = new Map<string, string>()
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => data.get(key),
      setItem: (key: string, value: string) => data.set(key, value),
    })
    vi.stubGlobal('fetch', vi.fn())
  })

  test('handles real overlap, preserves changes on reload and releases a cancelled slot', async () => {
    const svc = demo([fixture], users)
    expect(await svc.available(input, [])).toBe(false)
    await expect(svc.book(input)).rejects.toThrow('already booked')
    const added = await svc.changeMember(fixture, 'add', 'Priya')
    await expect(svc.cancel(fixture)).rejects.toThrow('meeting changed')
    const updated = await svc.changeMember(added, 'update', 'Priya', 'optional')
    expect(updated.members.find((m) => m.id === 'Priya')?.role).toBe('optional')
    const removed = await svc.changeMember(updated, 'remove', 'Priya')
    const cancelled = await svc.cancel(removed)
    expect(cancelled.version).toBe(5)
    const reloaded = demo([fixture], users)
    expect(await reloaded.available(input, [])).toBe(true)
    expect(await reloaded.list(from, to)).toEqual([cancelled])
    const history = await reloaded.history(cancelled)
    expect(history.events.map((e) => e.version)).toEqual([5, 4, 3, 2, 1])
    expect(history.next_before_version).toBeNull()
    expect((await reloaded.history(cancelled, 3)).events.map((e) => e.version)).toEqual([2, 1])
    expect(fetch).not.toHaveBeenCalled()
  })

  test('uses a specific confirmation for each change and keeps conversation focus', async () => {
    const svc = demo([], users)
    const id = await svc.start()
    const ask = (text: string, proposal?: string | null) => svc.send(id, text, proposal ?? undefined)
    expect((await ask('What’s on my calendar today?')).reply).toContain('No meetings')
    expect((await ask('Is Rahul free tomorrow at 3 PM?')).reply).toContain('are free')
    const create = await ask('Book a meeting with Priya tomorrow at 10 AM for 30 minutes.')
    expect(create.proposal_id).toBeTruthy()
    await ask('yes', 'another-preview')
    expect(await svc.list(from, to)).toHaveLength(0)
    await ask('yes', create.proposal_id)
    await ask('yes', create.proposal_id)
    expect(await svc.list(from, to)).toHaveLength(1)
    expect((await ask('Who is attending?')).reply).toContain('Priya')
    await ask('yes', (await ask('Add Rahul')).proposal_id)
    await ask('yes', (await ask('Move it to 11 AM')).proposal_id)
    const [moved] = await svc.list(from, to)
    expect(moved.version).toBe(3)
    expect(new Date(moved.start_at).getHours()).toBe(11)
    expect(moved.members).toHaveLength(3)
    await ask('no', (await ask('Cancel it')).proposal_id)
    expect((await svc.list(from, to))[0].status).toBe('scheduled')
    await ask('yes', (await ask('Cancel that meeting.')).proposal_id)
    expect((await svc.list(from, to))[0].status).toBe('cancelled')
    expect((await svc.runs(id)).filter((row) => row.event.status === 'committed')).toHaveLength(4)
    expect(fetch).not.toHaveBeenCalled()
  })

  test('accepts natural rescheduling dates without discarding qualifiers', async () => {
    const svc = demo([fixture], users)
    const id = await svc.start()
    await svc.send(id, 'Show Planning')
    for (const request of [
      'Move it to tomorrow at 5 PM UTC',
      'Move it to tomorrow at 5 PM or 6 PM',
      'Move it to today tomorrow at 5 PM',
      'Move it to 5 PM if possible',
    ]) {
      expect((await svc.send(id, request)).proposal_id).toBeFalsy()
    }
    for (const request of [
      'Move it to tomorrow at 5 PM',
      'Please reschedule it for 5 PM tomorrow.',
      'Could you move it to tomorrow 5 PM?',
    ]) {
      const preview = await svc.send(id, request)
      expect(preview.proposal_id).toBeTruthy()
      expect(preview.reply).toContain('Jan 2 • 5:00 PM')
    }
  })

  test('finds the next meeting across days, skips ongoing calls and retains the selected item', async () => {
    const svc = demo([fixture], users)
    const id = await svc.start()
    const preview = await svc.send(id, 'Book with Priya tomorrow at 10 AM')
    await svc.send(id, 'Yes please!', preview.proposal_id!)
    const next = await svc.send(id, 'What’s my next meeting?')
    expect(next.reply).toContain('Meeting with Priya')
    expect(next.reply).not.toContain('Planning')
    expect((await svc.send(id, 'Who is attending?')).reply).toContain('Priya')
    const upcoming = await svc.send(id, 'Show my upcoming meetings')
    expect(upcoming.reply).toContain('Meeting with Priya')
    expect(upcoming.reply).toContain('Planning')
    expect((await svc.send(id, 'Cancel it')).proposal_id).toBeFalsy()
    vi.setSystemTime(new Date(2030, 0, 2, 10, 10))
    const after = await svc.send(id, 'When is my next appointment?')
    expect(after.reply).toContain('Planning')
    expect(after.reply).not.toContain('Meeting with Priya')
  })

  test('clears stale meeting focus when a new request does not book', async () => {
    const svc = demo([fixture], users)
    const id = await svc.start()
    for (const text of [
      'Is Rahul free tomorrow at 10 AM?',
      'Book with Alex tomorrow at 10 AM',
      'Book with Priya tomorrow at 10 AM',
    ]) {
      await svc.send(id, 'Show Planning')
      const offer = await svc.send(id, text)
      if (offer.proposal_id) await svc.send(id, 'No thanks', offer.proposal_id)
      expect((await svc.send(id, 'Cancel it')).proposal_id).toBeFalsy()
    }
  })

  test('a cancellation-only response cannot approve another kind of change', async () => {
    const svc = demo([], users)
    const id = await svc.start()
    const offer = await svc.send(id, 'Book with Priya tomorrow at 10 AM')
    await svc.send(id, 'Yes, cancel it', offer.proposal_id!)
    expect(await svc.list(from, to)).toHaveLength(0)
  })

  test('bounds month listings and does not silently discard unknown filters', async () => {
    const svc = demo([fixture], users)
    const id = await svc.start()
    expect((await svc.send(id, 'Show my upcoming meetings next month')).reply).toContain('No meetings')
    expect((await svc.send(id, 'Show my upcoming meetings this month')).reply).toContain('Planning')
    expect((await svc.send(id, 'Show my upcoming meetings in Berlin')).reply).toContain('Try')
    expect((await svc.send(id, 'Cancel it')).proposal_id).toBeFalsy()
  })

  test('a malformed move to a different meeting cannot expose the earlier selection', async () => {
    const svc = demo([fixture], users)
    const id = await svc.start()
    await svc.send(id, 'Show Planning')
    await svc.send(id, 'Move Missing to tomorrow at 8 AM UTC')
    expect((await svc.send(id, 'Cancel it')).proposal_id).toBeFalsy()
  })

  test('binds guest edits to the named meeting, independent of focus', async () => {
    const svc = demo([fixture], users)
    const other = await svc.book({
      ...input,
      title: 'Priya optional review',
      member_ids: [],
      start_at: '2030-01-04T15:00:00Z',
      end_at: '2030-01-04T16:00:00Z',
    })
    const id = await svc.start()
    await svc.send(id, 'Show Planning')
    expect((await svc.send(id, 'Add Rahul to Missing')).proposal_id).toBeFalsy()
    const edit = await svc.send(id, 'Add Rahul to Priya optional review')
    expect(edit.reply).toContain('Rahul as required for “Priya optional review”')
    await svc.send(id, 'Yes', edit.proposal_id!)
    const [first, second] = await svc.list(from, to)
    expect(first.version).toBe(1)
    expect(second).toMatchObject({ id: other.id, version: 2 })
    expect(second.members[1]).toMatchObject({ name: 'Rahul', role: 'required' })
  })

  test('does not silently reinterpret unsupported days, guests, time zones or quoted title words', async () => {
    const svc = demo([], users)
    const id = await svc.start()
    for (const message of [
      'Book a meeting with Priya at 11 PM next Friday',
      'Book with Sam tomorrow at 3 PM PST',
      'Book with Priya at 4 PM and Rahul',
      'Book it today or tomorrow at 9 AM',
      'Book with Priya today at 9 AM or 10 AM',
      'Are Sam and Bob available tomorrow at 10 AM?',
    ])
      expect((await svc.send(id, message)).proposal_id).toBeFalsy()
    const preview = await svc.send(
      id,
      'Book a meeting titled "Rahul today at 11 AM" with Priya tomorrow at 10 AM',
    )
    expect(preview.proposal_id).toBeTruthy()
    await svc.send(id, 'yes', preview.proposal_id!)
    const [item] = await svc.list(from, to)
    expect(item.title).toBe('Rahul today at 11 AM')
    expect(item.members.map((m) => m.name)).toEqual(['Alice', 'Priya'])
    expect(new Date(item.start_at)).toEqual(new Date(2030, 0, 2, 10))
  })

  test('loads safe records and ignores corrupt demo members and history', async () => {
    const row = {
      item: { ...fixture, version: 101 },
      history: Array.from({ length: 101 }, (_, i) => ({
        version: 101 - i,
        created_at: from.toISOString(),
        actor_id: fixture.organizer_id,
        tool: i === 100 ? 'book_appointment' : 'reschedule_appointment',
        changes: {},
      })),
    }
    localStorage.setItem(
      'domesly.demo.v1',
      JSON.stringify([
        row,
        { item: { ...fixture, id: 'bad', members: [null] }, history: [] },
        { item: { ...fixture, id: 'broken' }, history: [{}] },
      ]),
    )
    const svc = demo([], users)
    expect(await svc.list(from, to)).toEqual([row.item])
    const first = await svc.history(row.item)
    expect(first.events).toHaveLength(100)
    expect(first.next_before_version).toBe(2)
    expect(await svc.history(row.item, 2)).toEqual({ events: [row.history[100]], next_before_version: null })
  })

  test('a failed or ambiguous selection cannot leave the previous meeting open for changes', async () => {
    const svc = demo([fixture], users)
    const id = await svc.start()
    await svc.send(id, 'Show Planning')
    await svc.send(id, 'Show Missing')
    expect((await svc.send(id, 'Cancel it')).proposal_id).toBeFalsy()
    await svc.send(id, 'Show Planning')
    await svc.book({ ...input, start_at: '2030-01-05T15:00:00Z', end_at: '2030-01-05T16:00:00Z' })
    await svc.send(id, 'Show Planning')
    expect((await svc.send(id, 'Move it to 3 PM')).proposal_id).toBeFalsy()
  })

  test('does not overwrite a damaged calendar with the sample week', async () => {
    const broken = '{"unfinished":'
    localStorage.setItem('domesly.demo.v1', broken)
    const svc = demo([fixture], users)
    expect(await svc.list(from, to)).toEqual([fixture])
    await svc.cancel(fixture)
    expect(localStorage.getItem('domesly.demo.v1')).toBe(broken)
    expect(svc.storageWarning).toMatch(/damaged/)
  })

  test('warns about a failed write and keeps edits available in memory', async () => {
    vi.stubGlobal('localStorage', {
      getItem: () => null,
      setItem() {
        throw new DOMException('Quota exceeded', 'QuotaExceededError')
      },
    })
    const svc = demo([], users)
    const id = await svc.start()
    const preview = await svc.send(id, 'Book with Priya tomorrow at 10 AM')
    const answer = await svc.send(id, 'yes', preview.proposal_id!)
    expect(svc.storageWarning).toMatch(/reload/)
    expect(answer.reply).toContain('this tab')
    const [item] = await svc.list(from, to)
    expect(item.title).toBe('Meeting with Priya')
    expect((await svc.runs(id)).at(-1)?.event.summary).toContain('this tab')
  })

  test('a direct guest question never reports the focused meeting instead of its named target', async () => {
    const svc = demo([fixture], users)
    const id = await svc.start()
    await svc.book({
      ...input,
      title: 'Other',
      member_ids: ['Priya'],
      start_at: '2030-01-05T15:00:00Z',
      end_at: '2030-01-05T16:00:00Z',
    })
    await svc.send(id, 'Show Planning')
    const answer = await svc.send(id, 'Who is attending Other?')
    expect(answer.reply).toContain('Priya')
    expect(answer.reply).not.toContain('Rahul')
  })

  test('declines unknown guests, expired previews and stale edits', async () => {
    const svc = demo([fixture], users)
    const id = await svc.start()
    expect((await svc.send(id, 'Book with Sam and Bob tomorrow at 10 AM')).proposal_id).toBeFalsy()
    await svc.send(id, 'Show Planning')
    const expired = await svc.send(id, 'Cancel it')
    vi.advanceTimersByTime(300_001)
    await svc.send(id, 'yes', expired.proposal_id!)
    const stale = await svc.send(id, 'Cancel it')
    await svc.changeMember(fixture, 'add', 'Sam')
    await svc.send(id, 'yes', stale.proposal_id!)
    expect((await svc.list(from, to))[0].status).toBe('scheduled')
  })
})

describe('live API client', () => {
  const token = 'opaque-token'
  const workspace = { me: users[0], users }
  const enqueue = (...responses: Response[]) => {
    const fetch = vi.fn(async (_path: string, _options: RequestInit) => {
      const response = responses.shift()
      if (!response) throw new Error('Unexpected call')
      return response
    })
    vi.stubGlobal('fetch', fetch)
    return fetch.mock.calls
  }
  const body = (data: unknown) => Response.json(data)

  test('follows cursors with an unchanged date window and sends versioned edits', async () => {
    const calls = enqueue(
      body(workspace),
      body({ appointments: [fixture], next_cursor: 'more' }),
      body({ appointments: [], next_cursor: null }),
      body(fixture),
      body(fixture),
    )
    const svc = await connect('Bearer ' + token)
    expect(calls[0][0]).toBe('/api/v1/workspace')
    expect(svc.me).toEqual(users[0])
    expect(await svc.list(from, to)).toEqual([fixture])
    expect(calls[2][0]).toBe(calls[1][0] + '&cursor=more')
    await svc.changeMember(fixture, 'remove', 'Rahul')
    await svc.cancel(fixture)
    expect(calls[3][0]).toBe('/api/v1/appointments/fixture/members/Rahul?expected_version=1')
    expect(calls[3][1]).toMatchObject({ method: 'DELETE', body: undefined })
    expect(calls[4][0]).toBe('/api/v1/appointments/fixture/cancel?expected_version=1')
    const headers = (i: number) => new Headers(calls[i][1].headers)
    expect(headers(0).get('Authorization')).toBe('Bearer ' + token)
    expect(headers(3).get('Idempotency-Key')).not.toBe(headers(4).get('Idempotency-Key'))
  })

  test('reconciles an unavailable booking response by operation ID', async () => {
    const calls = enqueue(body(workspace), new Response('', { status: 503 }), body({ result: fixture }))
    const service = await connect(token)
    expect(await service.book(input)).toEqual(fixture)
    const key = new Headers(calls[1][1].headers).get('Idempotency-Key')
    expect(calls[2][0]).toBe('/api/v1/operations/' + key)
  })

  test('retries an uncertain message with identical proposal and idempotency keys', async () => {
    const calls = enqueue(
      body(workspace),
      body({ id: 'session' }),
      new Response('', { status: 504 }),
      body({ reply: 'Booked' }),
    )
    const service = await connect(token)
    const id = await service.start()
    const key = crypto.randomUUID()
    await expect(service.send(id, 'yes', 'preview', key)).rejects.toThrow('Could not confirm')
    expect((await service.send(id, 'yes', 'preview', key)).reply).toBe('Booked')
    expect(calls[2][0]).toBe('/agent/api/v1/conversations/session/messages')
    expect(calls[2][1].headers).toEqual(calls[3][1].headers)
    expect(JSON.parse(String(calls[3][1].body))).toEqual({ message: 'yes', proposal_id: 'preview' })
  })

  test('loads history on demand and rejects cursor cycles and non-decreasing history versions', async () => {
    const calendar = (cursor: string) => body({ appointments: [fixture], next_cursor: cursor })
    const history = (version: number) => body({ events: [{ version }], next_before_version: version })
    const calls = enqueue(
      body(workspace),
      calendar('first'),
      calendar('second'),
      calendar('first'),
      history(8),
      history(9),
      body({ events: [{ version: 7 }], next_before_version: null }),
    )
    const service = await connect(token)
    await expect(service.list(from, to)).rejects.toThrow('repeated page')
    const page = await service.history(fixture)
    expect(page.next_before_version).toBe(8)
    expect(calls).toHaveLength(5)
    await expect(service.history(fixture, 8)).rejects.toThrow('invalid page')
    expect(calls[5][0]).toBe('/api/v1/appointments/fixture/history?before_version=8')
    const last = await service.history(fixture, 8)
    expect(last).toEqual({ events: [{ version: 7 }], next_before_version: null })
    expect(calls).toHaveLength(7)
  })

  test('a new turn with identical text receives a fresh idempotency key', async () => {
    const calls = enqueue(body(workspace), new Response('', { status: 504 }), body({ reply: 'Updated' }))
    const service = await connect(token)
    await expect(service.send('id', 'Move it')).rejects.toThrow('Could not confirm')
    await service.send('id', 'Move it')
    const key = (i: number) => new Headers(calls[i][1].headers).get('Idempotency-Key')
    expect(key(1)).toBeTruthy()
    expect(key(2)).not.toBe(key(1))
  })

  test('refuses invalid credentials without falling back to the browser demo', async () => {
    enqueue(new Response('', { status: 401 }))
    await expect(connect(token)).rejects.toThrow('Invalid or expired')
  })

  test('stays in the current session when a workspace response lacks an identity', async () => {
    enqueue(body({ users }))
    await expect(connect(token)).rejects.toThrow('Could not load the live account')
  })
})
