import { addDays, addMinutes, format, parseISO, startOfDay, startOfWeek } from 'date-fns'
import type { HistoryEntry, Meeting, Member, Reply, Service, Slot, Step, User } from './types'

const storageKey = 'domesly.demo.v1'
const time = (iso: string) => Date.parse(iso)
const when = (slot: Slot) => format(parseISO(slot.start_at), 'EEE, MMM d • h:mm a')
const duration = (slot: Slot) => (time(slot.end_at) - time(slot.start_at)) / 60_000
const overlap = (a: Slot, b: Slot) => time(a.start_at) < time(b.end_at) && time(b.start_at) < time(a.end_at)
const zone = () => Intl.DateTimeFormat().resolvedOptions().timeZone

type RecordRow = { item: Meeting; history: HistoryEntry[] }
type Proposal = { id: string; tool: string; expires: number; apply: () => Promise<Meeting> }
type Conversation = { focus?: Meeting; pending?: Proposal; steps: Step[] }

function validateSlot(slot: Slot) {
  const minutes = duration(slot)
  if (!Number.isFinite(minutes) || minutes < 5 || minutes > 480) {
    throw new Error('Choose a meeting length between 5 minutes and 8 hours.')
  }
  if (time(slot.start_at) <= Date.now()) throw new Error('Pick a future start time.')
}

function restore() {
  const rows = new Map<string, RecordRow>()
  try {
    const saved: RecordRow[] = JSON.parse(localStorage.getItem(storageKey) || '[]')
    for (const row of saved) {
      if (
        Array.isArray(row?.item?.members) &&
        Array.isArray(row.history) &&
        typeof row.item.title === 'string' &&
        Number.isFinite(duration(row.item))
      ) {
        rows.set(row.item.id, row)
      }
    }
  } catch {
    // Storage can be disabled in private browsing. The demo also works in memory.
  }
  return rows
}

/** Browser-only sample calendar. This module never sends a request. */
export function demo(seed: Meeting[], users: User[]): Service {
  const me = users[0]
  const rows = restore()
  const chats = new Map<string, Conversation>()
  const meetings = () => Array.from(rows.values(), (row) => row.item)
  const free = (slot: Slot, skipId?: string) =>
    !meetings().some((item) => item.id !== skipId && item.status === 'scheduled' && overlap(item, slot))

  function persist() {
    try {
      localStorage.setItem(storageKey, JSON.stringify([...rows.values()]))
    } catch {
      // The current tab still has the latest changes.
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

  // Stable seed IDs preserve edits and cancellations when a new week is added.
  for (const item of seed) {
    if (!rows.has(item.id) && (item.status === 'cancelled' || free(item))) {
      record(item, 'book_appointment')
    }
  }
  persist()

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
    me,
    users,
    async list(from, to) {
      return meetings()
        .filter((m) => time(m.start_at) < to.getTime() && time(m.end_at) > from.getTime())
        .sort((a, b) => time(a.start_at) - time(b.start_at))
    },
    async available(slot, ids) {
      validateSlot(slot)
      ids.forEach((id) => guest(id))
      return free(slot)
    },
    async book(data) {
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
    },
    async reschedule(item, slot) {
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
    },
    async cancel(item) {
      return commit({ ...current(item), status: 'cancelled' }, 'cancel_appointment', {
        new_status: 'cancelled',
      })
    },
    async changeMember(item, action, id, role = 'required') {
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
    },
    async history(item) {
      return rows.get(item.id)?.history ?? []
    },
    async start() {
      const id = crypto.randomUUID()
      chats.set(id, { steps: [] })
      return id
    },
    async send(id, message, proposalId) {
      const chat = chats.get(id)
      if (!chat) throw new Error('Start a new conversation.')
      return respond(service, chat, meetings(), message.trim(), proposalId)
    },
    async runs(id) {
      return chats.get(id)?.steps.slice(-100) ?? []
    },
  }
  return service
}

function requestedTime(message: string, day: Date, minutes: number): Slot | undefined {
  const clock = message.match(/\b(1[0-2]|[1-9])(?::([0-5]\d))?\s*([ap])m\b/i)
  if (!clock) return
  const start = new Date(day)
  const hour = (Number(clock[1]) % 12) + (clock[3].toLowerCase() === 'p' ? 12 : 0)
  start.setHours(hour, Number(clock[2] || 0), 0, 0)
  if (start.getHours() !== hour) return
  return { start_at: start.toISOString(), end_at: addMinutes(start, minutes).toISOString(), timezone: zone() }
}

// This limited interpreter is only for local sample data. Live messages go to the agent.
async function respond(
  service: Service,
  chat: Conversation,
  items: Meeting[],
  text: string,
  proposalId?: string,
): Promise<Reply> {
  const turn_id = crypto.randomUUID()
  let step = 0
  function trace(tool: string, status: string, summary: string) {
    chat.steps.push({
      turn_id,
      step: ++step,
      created_at: new Date().toISOString(),
      event: { tool, status, summary },
    })
  }
  function answer(reply: string, id?: string): Reply {
    return { turn_id, status: 'completed', reply, proposal_id: id }
  }
  function propose(tool: string, question: string, apply: Proposal['apply']) {
    const id = crypto.randomUUID()
    chat.pending = { id, tool, apply, expires: Date.now() + 300_000 }
    trace(tool, 'proposed', 'Waiting for your confirmation.')
    return answer(question, id)
  }
  if (proposalId || /^(?:yes|no|confirm|decline)[.!]?$/i.test(text)) {
    const preview = chat.pending
    if (!preview || preview.id !== proposalId || preview.expires < Date.now()) {
      return answer('Select the action on the current preview, or request a new one.')
    }
    chat.pending = undefined
    if (!/^(yes|confirm)[.!]?$/i.test(text)) {
      trace(preview.tool, 'declined', 'No changes made.')
      return answer('No changes made.')
    }
    try {
      const result = await preview.apply()
      chat.focus = result
      trace(preview.tool, 'committed', `Saved version ${result.version} in this browser.`)
      const action =
        preview.tool === 'book_appointment'
          ? 'Booked'
          : result.status === 'cancelled'
            ? 'Cancelled'
            : 'Updated'
      return answer(`${action} “${result.title}” · ${when(result)}.`)
    } catch (error) {
      trace(preview.tool, 'rejected', 'No changes made.')
      return answer(error instanceof Error ? error.message : 'Could not update that meeting.')
    }
  }
  chat.pending = undefined
  const today = startOfDay(new Date())
  const tomorrow = /\btomorrow\b/i.test(text)
  const day = tomorrow ? addDays(today, 1) : today
  const active = items.filter((item) => item.status === 'scheduled')
  const words = text.toLowerCase().split(/[^a-z]+/)
  const names = service.users.filter(
    (user) => user.id !== service.me.id && words.includes(user.name.toLowerCase()),
  )
  if (names.length) trace('find_users', 'ok', 'Matched guests in the sample directory.')

  const booking = /^(?:please )?(book|schedule|create)\b/i.test(text)
  if (booking || /\b(free|available|availability)\b/i.test(text)) {
    const guests =
      text.match(/\bwith\s+(.+?)(?:\s+(?:today|tomorrow|at|for|on|titled)\b|[?.!]|$)/i)?.[1] ??
      text.match(/^is\s+(.+?)\s+(?:free|available)\b/i)?.[1]
    if (
      guests &&
      guests
        .split(/\s+and\s+|,\s*/i)
        .some((name) => !names.some((person) => person.name.toLowerCase() === name.trim().toLowerCase()))
    )
      return answer('Choose Rahul, Priya or Sam for this demo.')
    const length = text.match(/(\d+)\s*[- ]?\s*(min(?:ute)?s?|hours?)\b/i)
    const mins = length ? Number(length[1]) * (/hour/i.test(length[2]) ? 60 : 1) : 30
    const slot = requestedTime(text, day, mins)
    if (!slot) return answer('Include a time, for example “Is Rahul free tomorrow at 3 PM?”')
    const ids = names.map((n) => n.id)
    const who = names.length ? 'You and ' + names.map((n) => n.name).join(', ') : 'You'
    try {
      const available = await service.available(slot, ids)
      trace('check_availability', 'ok', available ? 'Slot available.' : 'Calendar conflict.')
      if (!available) return answer(`There’s a conflict at ${when(slot)}. Try another time.`)
    } catch (error) {
      return answer(error instanceof Error ? error.message : 'Choose another time.')
    }
    if (!booking) return answer(`${who} are free at ${when(slot)} for ${mins} minutes.`)
    const custom = text.match(/["“]([^"”]+)["”]/)?.[1]
    const suffix = names.length ? ' with ' + names.map((n) => n.name).join(' and ') : ''
    const title = custom || 'Meeting' + suffix
    return propose(
      'book_appointment',
      `Book “${title}”${custom ? suffix : ''} for ${when(slot)} (${mins} min)?`,
      () => service.book({ ...slot, title, member_ids: ids }),
    )
  }

  const selection = text.match(/^(?:show|cancel|move|reschedule)\s+(.+?)(?:\s+to\s+\d.*)?[.!?]?$/i)?.[1]
  const explicit =
    selection && !/^(?:(?:that|this|the|my)\s+)?(?:it|meeting|appointment|event|call)$/i.test(selection)
  const matches = explicit
    ? active.filter((m) => m.id === selection || m.title.toLowerCase() === selection.toLowerCase())
    : []
  if (matches.length > 1) return answer('More than one meeting has this title. Select one in the calendar.')
  const named = matches[0]
  if (
    explicit &&
    !named &&
    !/^show .*\b(calendar|agenda|meetings|schedule|today|tomorrow|week|upcoming|next)\b/i.test(text)
  ) {
    return answer('I could not find that meeting. Try “Show” followed by its exact title.')
  }
  const target = named ?? chat.focus
  if (
    named ||
    /^(?:move|reschedule|cancel|invite|add|remove|make|who)\b/i.test(text) ||
    /^show it\b/i.test(text)
  ) {
    if (!target) return answer('Which meeting? Say “Show” followed by its title.')
    chat.focus = target
    trace('get_appointment', 'ok', `Selected “${target.title}”.`)
    if (/^cancel\b/i.test(text)) {
      return propose('cancel_appointment', `Cancel “${target.title}” at ${when(target)} for everyone?`, () =>
        service.cancel(target),
      )
    }
    if (/^(move|reschedule)\b/i.test(text)) {
      const date = tomorrow || /\btoday\b/i.test(text) ? day : parseISO(target.start_at)
      const slot = requestedTime(text, date, duration(target))
      if (!slot) return answer('Try “Move it to 11 AM”.')
      return propose('reschedule_appointment', `Move “${target.title}” to ${when(slot)}?`, () =>
        service.reschedule(target, slot),
      )
    }
    if (/^(invite|add|remove|make)\b/i.test(text)) {
      if (names.length !== 1) return answer('Name one guest at a time. Try “Add Priya”.')
      const action = /^remove/i.test(text) ? 'remove' : /^make/i.test(text) ? 'update' : 'add'
      const role = /optional/i.test(text) ? 'optional' : 'required'
      const question =
        action === 'remove'
          ? `Remove ${names[0].name} from “${target.title}”?`
          : `Set ${names[0].name} as ${role} for “${target.title}”?`
      return propose(`${action}_meeting_member`, question, () =>
        service.changeMember(target, action, names[0].id, role),
      )
    }
    return answer(`${target.title} · ${when(target)} · ${target.members.map((m) => m.name).join(', ')}.`)
  }
  if (/\b(calendar|agenda|meetings|schedule|today|tomorrow|week|upcoming|next)\b/i.test(text)) {
    const week = /\bweek\b/i.test(text)
    const from = week
      ? startOfWeek(addDays(today, /next week/i.test(text) ? 7 : 0), { weekStartsOn: 1 })
      : day
    const end = addDays(from, week ? 7 : 1)
    const list = active
      .filter((item) => time(item.start_at) < +end && time(item.end_at) > +from)
      .sort((a, b) => time(a.start_at) - time(b.start_at))
    chat.focus = list.length === 1 ? list[0] : undefined
    trace('list_appointments', 'ok', `Found ${list.length} scheduled meetings.`)
    return answer(
      list.map((item) => `${when(item)} · ${item.title}`).join('\n') ||
        'No meetings scheduled for that period.',
    )
  }
  return answer('Try “What’s on my calendar today?” or “Book with Priya tomorrow at 10 AM”.')
}
