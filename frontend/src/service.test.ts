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
    expect((await reloaded.history(cancelled)).map((e) => e.version)).toEqual([5, 4, 3, 2, 1])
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
  const token = 'header.' + btoa('{"sub":"Alice"}') + '.signature'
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
      body({ users }),
      body({ appointments: [fixture], next_cursor: 'more' }),
      body({ appointments: [], next_cursor: null }),
      body(fixture),
      body(fixture),
    )
    const svc = await connect('Bearer ' + token)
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
    const calls = enqueue(body({ users }), new Response('', { status: 503 }), body({ result: fixture }))
    const service = await connect(token)
    expect(await service.book(input)).toEqual(fixture)
    const key = new Headers(calls[1][1].headers).get('Idempotency-Key')
    expect(calls[2][0]).toBe('/api/v1/operations/' + key)
  })

  test('retries an uncertain message with identical proposal and idempotency keys', async () => {
    const calls = enqueue(
      body({ users }),
      body({ id: 'session' }),
      new Response('', { status: 504 }),
      body({ reply: 'Booked' }),
    )
    const service = await connect(token)
    const id = await service.start()
    await expect(service.send(id, 'yes', 'preview')).rejects.toThrow('Could not confirm')
    expect((await service.send(id, 'yes', 'preview')).reply).toBe('Booked')
    expect(calls[2][0]).toBe('/agent/api/v1/conversations/session/messages')
    expect(calls[2][1].headers).toEqual(calls[3][1].headers)
    expect(JSON.parse(String(calls[3][1].body))).toEqual({ message: 'yes', proposal_id: 'preview' })
  })

  test('refuses invalid credentials without falling back to the browser demo', async () => {
    enqueue(new Response('', { status: 401 }))
    await expect(connect(token)).rejects.toThrow('Invalid or expired')
  })
})
