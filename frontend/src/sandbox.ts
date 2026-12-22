import { addDays, addMinutes, format, parseISO, startOfDay, startOfWeek } from 'date-fns'
import { repeatedTime } from './dates'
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

function restore(value: string | null) {
  const rows = new Map<string, RecordRow>()
  if (!value) return rows
  const validText = (s: unknown) => typeof s === 'string' && !!s.trim()
  const validTime = (s: unknown) => typeof s === 'string' && Number.isFinite(Date.parse(s))
  try {
    const saved: RecordRow[] = JSON.parse(value)
    if (!Array.isArray(saved)) return rows
    for (const row of saved) {
      const item = row?.item
      if (
        validText(item?.id) &&
        validText(item.title) &&
        validText(item.organizer_id) &&
        Number.isSafeInteger(item.version) &&
        item.version > 0 &&
        validTime(item.start_at) &&
        validTime(item.end_at) &&
        duration(item) > 0 &&
        (item.status === 'scheduled' || item.status === 'cancelled') &&
        Array.isArray(item.members) &&
        item.members.length &&
        item.members.every(
          (m) =>
            validText(m?.id) && validText(m.name) && ['organizer', 'optional', 'required'].includes(m.role),
        ) &&
        Array.isArray(row.history) &&
        row.history.every(
          (e) => validTime(e?.created_at) && validText(e.tool) && e.changes && typeof e.changes === 'object',
        )
      )
        rows.set(item.id, row)
    }
  } catch {
    // A damaged local snapshot must not prevent the calendar from opening.
  }
  return rows
}

/** Browser-only sample calendar. This module never sends a request. */
export function demo(seed: Meeting[], users: User[]): Service {
  const me = users[0]
  let rows = new Map<string, RecordRow>()
  let snapshot: string | null | undefined
  let memoryOnly = false
  const chats = new Map<string, Conversation>()
  const meetings = () => Array.from(rows.values(), (row) => row.item)
  const free = (slot: Slot, skipId?: string) =>
    !meetings().some((item) => item.id !== skipId && item.status === 'scheduled' && overlap(item, slot))

  function persist() {
    if (memoryOnly) return
    try {
      snapshot = JSON.stringify([...rows.values()])
      localStorage.setItem(storageKey, snapshot)
    } catch {
      memoryOnly = true
    }
  }

  // Keep the check, version comparison and write inside one cross-tab lock.
  // All operations inside the lock are synchronous, including the no-lock fallback.
  async function access<T>(operation: () => T): Promise<T> {
    function run() {
      if (!memoryOnly) {
        try {
          const latest = localStorage.getItem(storageKey) ?? null
          if (snapshot === undefined || latest !== snapshot) {
            rows = restore(latest)
            snapshot = latest
          }
        } catch {
          memoryOnly = true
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
    return typeof window !== 'undefined' && navigator.locks ? navigator.locks.request(storageKey, run) : run()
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
    async history(item) {
      return access(() => {
        return rows.get(item.id)?.history ?? []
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

const localClock = /\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*([ap])m\b/i

function requestedTime(message: string, day: Date, minutes: number): Slot | undefined {
  const clock = message.match(localClock)
  if (!clock) return
  const start = new Date(day)
  const hour = (Number(clock[1]) % 12) + (clock[3].toLowerCase() === 'p' ? 12 : 0)
  start.setHours(hour, Number(clock[2] || 0), 0, 0)
  if (start.getHours() !== hour || start.getMinutes() !== Number(clock[2] || 0) || repeatedTime(start)) return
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
  function trace(tool: string, status: string, summary: string, result?: { id: string }) {
    chat.steps.push({
      turn_id,
      step: ++step,
      created_at: new Date().toISOString(),
      event: { tool, status, summary, result },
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
      trace(preview.tool, 'committed', `Saved version ${result.version} in this browser.`, { id: result.id })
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
  const active = items.filter((item) => item.status === 'scheduled')
  const quoted = text.match(/"([^"]+)"|“([^”]+)”/)
  const custom = quoted?.[1] ?? quoted?.[2]
  const command = quoted ? text.replace(quoted[0], ' ').trim() : text
  const tomorrow = /\btomorrow\b/i.test(command)
  const day = tomorrow ? addDays(today, 1) : today
  const booking = /^(?:please )?(book|schedule|create)\b/i.test(command)
  const availability = /^(?:is|are|check|when|am|what|do)\b.*\b(free|available|availability)\b/i.test(command)
  const member = /^(invite|add|remove|make)\b/i.test(text)
  const moving = /^(move|reschedule)\b/i.test(text)
  const directory = service.users.filter((user) => user.id !== service.me.id)
  const person = (name: string) =>
    directory.find((user) => user.name.toLowerCase() === name.trim().toLowerCase())
  if (booking || availability) {
    if (/["“”]/.test(command) || (/\b(?:titled|called|named)\b/i.test(command) && !custom))
      return answer('Put the meeting title in double quotes.')
    const guests =
      command.match(
        /\bwith\s+(.+?)(?:\s+(?:today|tomorrow|at|for|on|titled|called|named)\b|[?.!]|$)/i,
      )?.[1] ?? command.match(/^(?:is|are)\s+(.+?)\s+(?:free|available)\b/i)?.[1]
    const names: User[] = []
    if (guests && !/^i$/i.test(guests)) {
      for (const name of guests.split(/\s+and\s+|,\s*/i)) {
        const user = person(name)
        if (!user || names.includes(user))
          return answer('Choose Rahul, Priya or Sam once each for this demo.')
        names.push(user)
      }
    } else if (
      /\bwith\b/i.test(command) ||
      directory.some((user) => command.toLowerCase().includes(user.name.toLowerCase())) ||
      (availability && !/\b(i|my|me)\b/i.test(command))
    ) {
      return answer('Name your guests, for example “Book with Priya tomorrow at 10 AM”.')
    }
    if (names.length) trace('find_users', 'ok', 'Matched guests in the sample directory.')
    const length = command.match(/(\d+)\s*[- ]?\s*(min(?:ute)?s?|hours?)\b/i)
    // Reject any unparsed date, time zone, condition or extra participant.
    // The demo has no model to resolve these and must not guess a write.
    const extra = command
      .replace(guests || '', '')
      .replace(length?.[0] || '', '')
      .replace(localClock, '')
      .replace(/\b(today|tomorrow)\b/i, '')
      .replace(
        /\b(please|book|create|schedule|a|an|meeting|appointment|event|call|titled|called|named|with|at|for|on|is|are|am|i|me|my|check|free|available|availability)\b/gi,
        '',
      )
      .replace(/[.!?\s]/g, '')
    if (extra)
      return answer('Use today or tomorrow in your local time zone, or choose the date in the calendar.')
    const mins = length ? Number(length[1]) * (/hour/i.test(length[2]) ? 60 : 1) : 30
    const slot = requestedTime(command, day, mins)
    if (!slot) return answer('Include one unambiguous time, for example “Is Rahul free tomorrow at 3 PM?”')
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
    const suffix = names.length ? ' with ' + names.map((n) => n.name).join(' and ') : ''
    const title = custom || 'Meeting' + suffix
    return propose(
      'book_appointment',
      `Book “${title}”${custom ? suffix : ''} for ${when(slot)} (${mins} min)?`,
      () => service.book({ ...slot, title, member_ids: ids }),
    )
  }

  const guestRequest = text.match(
    /^(invite|add|remove|make)\s+(\S+?)(?:\s+(?:as\s+)?(optional|required))?(?:\s+(?:to|from|for|on)\s+(.+?))?[.!?]?$/i,
  )
  if (member && (!guestRequest || (/^make/i.test(text) && !guestRequest[3])))
    return answer('Try “Add Priya to Planning” or “Make Priya optional”.')
  const move = text.match(/^(?:move|reschedule)\s+(.+?)\s+to\s+(.+?)[.!?]?$/i)
  if (
    moving &&
    (!move ||
      move[2]
        .replace(localClock, '')
        .replace(/\b(today|tomorrow)\b/i, '')
        .trim())
  )
    return answer('Try “Move it to 11 AM”.')
  const selection = guestRequest?.[4] ?? move?.[1] ?? text.match(/^(?:show|cancel)\s+(.+?)[.!?]?$/i)?.[1]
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
  const target = named ?? active.find((item) => item.id === chat.focus?.id)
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
    if (move) {
      const date = /\btomorrow\b/i.test(move[2])
        ? addDays(today, 1)
        : /\btoday\b/i.test(move[2])
          ? today
          : parseISO(target.start_at)
      const slot = requestedTime(move[2], date, duration(target))
      if (!slot) return answer('Try “Move it to 11 AM”.')
      return propose('reschedule_appointment', `Move “${target.title}” to ${when(slot)}?`, () =>
        service.reschedule(target, slot),
      )
    }
    if (guestRequest) {
      const user = person(guestRequest[2])
      if (!user) return answer('Name one guest at a time. Try “Add Priya”.')
      const action = /^remove/i.test(text) ? 'remove' : /^make/i.test(text) ? 'update' : 'add'
      const role = guestRequest[3]?.toLowerCase() === 'optional' ? 'optional' : 'required'
      const question =
        action === 'remove'
          ? `Remove ${user.name} from “${target.title}”?`
          : `Set ${user.name} as ${role} for “${target.title}”?`
      return propose(`${action}_meeting_member`, question, () =>
        service.changeMember(target, action, user.id, role),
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
