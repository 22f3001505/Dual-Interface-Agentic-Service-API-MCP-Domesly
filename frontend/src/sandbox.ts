import { durationMinutes } from './dates'
import { respond, type Conversation } from './demoAssistant'
import type { HistoryEntry, Meeting, Member, Service, Slot, User } from './types'

export const storageKey = 'domesly.demo.v1'
const unavailable = 'Browser storage is unavailable. Demo changes stay in this tab until you reload.'
const time = Date.parse
const overlap = (a: Slot, b: Slot) => time(a.start_at) < time(b.end_at) && time(b.start_at) < time(a.end_at)
type RecordRow = { item: Meeting; history: HistoryEntry[] }

function validateSlot(slot: Slot) {
  const minutes = durationMinutes(slot)
  if (!Number.isFinite(minutes) || minutes < 5 || minutes > 480) {
    throw new Error('Choose a meeting length between 5 minutes and 8 hours.')
  }
  if (time(slot.start_at) <= Date.now()) throw new Error('Pick a future start time.')
}

function restore(value: string | null) {
  const rows = new Map<string, RecordRow>()
  if (value === null) return { rows, damaged: false }
  const validText = (s: unknown) => typeof s === 'string' && !!s.trim()
  const validTime = (s: unknown) => typeof s === 'string' && Number.isFinite(Date.parse(s))
  try {
    const saved: RecordRow[] = JSON.parse(value)
    if (!Array.isArray(saved)) return { rows, damaged: true }
    for (const row of saved) {
      const item = row?.item
      if (
        validText(item?.id) &&
        validText(item.title) &&
        validText(item.organizer_id) &&
        validText(item.timezone) &&
        Number.isSafeInteger(item.version) &&
        item.version > 0 &&
        validTime(item.start_at) &&
        validTime(item.end_at) &&
        durationMinutes(item) > 0 &&
        (item.status === 'scheduled' || item.status === 'cancelled') &&
        Array.isArray(item.members) &&
        item.members.length &&
        item.members.every(
          (m) =>
            validText(m?.id) && validText(m.name) && ['organizer', 'optional', 'required'].includes(m.role),
        ) &&
        item.members.some((m) => m.id === item.organizer_id && m.role === 'organizer') &&
        Array.isArray(row.history) &&
        row.history.every(
          (e) => validTime(e?.created_at) && validText(e.tool) && e.changes && typeof e.changes === 'object',
        )
      )
        rows.set(item.id, row)
    }
    // A partial restore is useful for inspection, but never overwrite the original.
    return { rows, damaged: rows.size !== saved.length }
  } catch {
    return { rows, damaged: true }
  }
}

/** Browser-only sample calendar. This module never sends a request. */
export function demo(seed: Meeting[], users: User[]): Service {
  const me = users[0]
  let rows = new Map<string, RecordRow>()
  let snapshot: string | null | undefined
  let storageWarning: string | undefined
  const chats = new Map<string, Conversation>()
  const meetings = () => Array.from(rows.values(), (row) => row.item)
  const free = (slot: Slot, skipId?: string) =>
    !meetings().some((item) => item.id !== skipId && item.status === 'scheduled' && overlap(item, slot))

  function persist() {
    if (storageWarning) return
    try {
      snapshot = JSON.stringify([...rows.values()])
      localStorage.setItem(storageKey, snapshot)
    } catch {
      storageWarning = unavailable
    }
  }

  // Keep the check, version comparison and write inside one cross-tab lock.
  // All operations inside the lock are synchronous, including the no-lock fallback.
  async function access<T>(operation: () => T): Promise<T> {
    function run() {
      if (!storageWarning) {
        try {
          const latest = localStorage.getItem(storageKey) ?? null
          if (snapshot === undefined || latest !== snapshot) {
            const restored = restore(latest)
            rows = restored.rows
            if (restored.damaged) {
              storageWarning =
                'Saved demo data is damaged. Changes stay in this tab until you reload. Reset the demo to start over.'
            }
            snapshot = latest
          }
        } catch {
          storageWarning = unavailable
        }
      }
      const count = rows.size
      for (const item of seed) {
        if (!rows.has(item.id) && (item.status === 'cancelled' || free(item)))
          record(item, 'book_appointment')
      }
      if (rows.size !== count) persist()
      return operation()
    }
    if (storageWarning || typeof window === 'undefined' || !navigator.locks) return run()
    // Some privacy settings deny locks as well as storage. Never retry an
    // operation that already ran inside a lock.
    let acquired = false
    try {
      return await navigator.locks.request(storageKey, () => {
        acquired = true
        return run()
      })
    } catch (error) {
      if (acquired || !(error instanceof DOMException) || error.name !== 'SecurityError') throw error
      storageWarning = unavailable
      return run()
    }
  }

  function record(item: Meeting, tool: string, changes: Record<string, unknown> = {}) {
    const created = Math.min(Date.now(), time(item.start_at))
    const event = {
      tool,
      version: item.version,
      changes,
      actor_id: item.organizer_id,
      created_at: new Date(created).toISOString(),
    }
    const previous = rows.get(item.id)?.history ?? []
    rows.set(item.id, { item, history: [event, ...previous] })
    return item
  }

  function guest(id: string, role: Member['role'] = 'required'): Member {
    const user = users.find((person) => person.id === id)
    if (!user) throw new Error('Choose a member of your workspace.')
    if (user.id === me.id && role !== 'organizer') throw new Error('The organizer is already included.')
    return { id, name: user.name, role }
  }

  function current(item: Meeting) {
    const value = rows.get(item.id)?.item
    if (!value || item.version !== value.version) throw new Error('The meeting changed. Select it again.')
    if (value.organizer_id !== me.id) throw new Error('Only the organizer can change this meeting.')
    if (value.status !== 'scheduled' || time(value.start_at) <= Date.now()) {
      throw new Error('Only upcoming scheduled meetings can change.')
    }
    return value
  }

  function commit(item: Meeting, tool: string, changes?: Record<string, unknown>) {
    const saved = record({ ...item, version: item.version + 1 }, tool, changes)
    persist()
    return saved
  }

  const service: Service = {
    mode: 'demo',
    get storageWarning() {
      return storageWarning
    },
    me,
    users,
    async get(id) {
      return access(() => {
        const item = rows.get(id)?.item
        if (!item) throw new Error('This meeting is no longer in the demo calendar.')
        return item
      })
    },
    async list(from, to) {
      return access(() => {
        return meetings()
          .filter((m) => time(m.start_at) < to.getTime() && time(m.end_at) > from.getTime())
          .sort((a, b) => time(a.start_at) - time(b.start_at))
      })
    },
    async available(slot, ids) {
      return access(() => {
        validateSlot(slot)
        ids.forEach((id) => guest(id))
        return free(slot)
      })
    },
    async book(data) {
      return access(() => {
        const { title, start_at, end_at, timezone, member_ids } = data
        validateSlot(data)
        if (!title.trim() || title.trim().length > 160) throw new Error('Enter a title up to 160 characters.')
        if (new Set(member_ids).size !== member_ids.length) throw new Error('Invite each guest only once.')
        if (!free(data)) throw new Error('That time is already booked.')
        const members = [guest(me.id, 'organizer'), ...member_ids.map((id) => guest(id))]
        return commit(
          {
            id: crypto.randomUUID(),
            title: title.trim(),
            organizer_id: me.id,
            members,
            start_at,
            end_at,
            timezone,
            status: 'scheduled',
            version: 0,
          },
          'book_appointment',
          { guest_count: member_ids.length, start_at, end_at, timezone },
        )
      })
    },
    async reschedule(item, slot) {
      return access(() => {
        const before = current(item)
        validateSlot(slot)
        if (!free(slot, item.id)) throw new Error('That time is already booked.')
        const { start_at, end_at, timezone } = slot
        if (
          time(start_at) === time(before.start_at) &&
          time(end_at) === time(before.end_at) &&
          timezone === before.timezone
        )
          throw new Error('Choose a different time.')
        return commit({ ...before, start_at, end_at, timezone }, 'reschedule_appointment', {
          before: { start_at: before.start_at, end_at: before.end_at },
          after: { start_at, end_at },
        })
      })
    },
    async cancel(item) {
      return access(() => {
        return commit({ ...current(item), status: 'cancelled' }, 'cancel_appointment', {
          new_status: 'cancelled',
        })
      })
    },
    async changeMember(item, action, id, role = 'required') {
      return access(() => {
        const value = current(item)
        const person = guest(id, role)
        const prior = value.members.find((m) => m.id === id)
        if (action === 'add' && prior) throw new Error('That guest is already attending.')
        if (action !== 'add' && !prior) throw new Error('That guest is not on the invitation.')
        if (action === 'update' && prior?.role === role) throw new Error('That role is already assigned.')
        const members = value.members.filter((m) => m.id !== id)
        if (action !== 'remove') members.push(person)
        return commit({ ...value, members }, `${action}_meeting_member`, {
          user_id: id,
          old_role: prior?.role ?? null,
          new_role: action === 'remove' ? null : role,
        })
      })
    },
    async history(item, before) {
      return access(() => {
        const history = rows.get(item.id)?.history ?? []
        // Match the API's newest-first, exclusive version cursor across tab updates.
        const start = before === undefined ? 0 : history.findIndex((e) => e.version < before)
        if (start < 0) return { events: [], next_before_version: null }
        const events = history.slice(start, start + 100)
        return {
          events,
          next_before_version: start + events.length < history.length ? events.at(-1)!.version : null,
        }
      })
    },
    async start() {
      const id = crypto.randomUUID()
      chats.set(id, { steps: [] })
      return id
    },
    async send(id, message, proposalId) {
      const chat = chats.get(id)
      if (!chat) throw new Error('Start a new conversation.')
      return respond(service, chat, await access(meetings), message.trim(), proposalId)
    },
    async runs(id) {
      return chats.get(id)?.steps.slice(-100) ?? []
    },
  }
  return service
}
