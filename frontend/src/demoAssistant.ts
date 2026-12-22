import {
  addDays,
  addMinutes,
  addMonths,
  format,
  parseISO,
  startOfDay,
  startOfMonth,
  startOfWeek,
} from 'date-fns'
import { durationMinutes, repeatedTime, zone } from './dates'
import { decision } from './decision'
import type { Meeting, Reply, Service, Slot, Step, User } from './types'

const time = Date.parse
const when = (slot: Slot) => format(parseISO(slot.start_at), 'EEE, MMM d • h:mm a')

type Proposal = { id: string; tool: string; expires: number; apply: () => Promise<Meeting> }
export type Conversation = { focus?: Meeting; pending?: Proposal; steps: Step[] }

const localClock = /\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*([ap])m\b/i

function requestedTime(message: string, day: Date, minutes: number): Slot | undefined {
  const clock = message.match(localClock)
  if (!clock) return
  const start = new Date(day)
  const hour = (Number(clock[1]) % 12) + (clock[3].toLowerCase() === 'p' ? 12 : 0)
  start.setHours(hour, Number(clock[2] || 0), 0, 0)
  if (start.getHours() !== hour || start.getMinutes() !== Number(clock[2] || 0) || repeatedTime(start)) return
  return { start_at: start.toISOString(), end_at: addMinutes(start, minutes).toISOString(), timezone: zone }
}

// This limited interpreter is only for local sample data. Live messages go to the agent.
export async function respond(
  service: Service,
  chat: Conversation,
  items: Meeting[],
  text: string,
  proposalId?: string,
): Promise<Reply> {
  text = text.replace(/^(?:please|can you|could you)\s+(?:please\s+)?/i, '')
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
  const choice = decision(text)
  if (proposalId || choice) {
    const preview = chat.pending
    if (!preview || preview.id !== proposalId || preview.expires <= Date.now()) {
      return answer('Select the action on the current preview, or request a new one.')
    }
    if (!choice || (choice === 'cancel' && preview.tool !== 'cancel_appointment'))
      return answer('This preview does not match your reply. Request a new one.')
    chat.pending = undefined
    if (choice === 'decline') {
      trace(preview.tool, 'declined', 'No changes made.')
      return answer('No changes made.')
    }
    try {
      const result = await preview.apply()
      chat.focus = result
      const localOnly = !!service.storageWarning
      const summary = localOnly
        ? `Updated version ${result.version} in this tab only.`
        : `Saved version ${result.version} in this browser.`
      trace(preview.tool, 'committed', summary, { id: result.id })
      const action =
        preview.tool === 'book_appointment'
          ? 'Booked'
          : result.status === 'cancelled'
            ? 'Cancelled'
            : 'Updated'
      const reply = answer(
        `${action} “${result.title}” · ${when(result)}.${localOnly ? ' Only in this tab until reload.' : ''}`,
      )
      if (preview.tool === 'book_appointment' || preview.tool === 'reschedule_appointment')
        reply.demoStart = result.start_at
      return reply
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
    chat.focus = undefined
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
  if (member && (!guestRequest || (/^make/i.test(text) && !guestRequest[3]))) {
    chat.focus = undefined
    return answer('Try “Add Priya to Planning” or “Make Priya optional”.')
  }
  const move = text.match(/^(?:move|reschedule)\s+(.+?)\s+(?:to|for)\s+(.+?)[.!?]?$/i)
  const roster = text.match(/^who(?: is|'s|’s) attending(?:\s+(.+?))?[.!?]?$/i)
  if (/^who\b/i.test(text) && !roster) {
    chat.focus = undefined
    return answer('Try “Who is attending?” or include the meeting title.')
  }
  const selection =
    guestRequest?.[4] ?? move?.[1] ?? roster?.[1] ?? text.match(/^(?:show|cancel)\s+(.+?)[.!?]?$/i)?.[1]
  const explicit =
    selection && !/^(?:(?:that|this|the|my)\s+)?(?:it|meeting|appointment|event|call)$/i.test(selection)
  // If an explicit selection fails or is ambiguous, a follow-up like
  // “Cancel it” must never silently fall back to the previous meeting.
  if (explicit) chat.focus = undefined
  // Allow either order, but only one day and one local clock time.
  if (moving) {
    if (!move) chat.focus = undefined
    const rest = move?.[2].replace(localClock, '#').trim()
    if (!rest || !/^(?:(?:today|tomorrow)\s+(?:at\s+)?#|(?:at\s+)?#(?:\s+(?:today|tomorrow))?)$/i.test(rest))
      return answer('Try “Move it to tomorrow at 5 PM” or “Move it to 11 AM”.')
  }
  const matches = explicit
    ? active.filter((m) => m.id === selection || m.title.toLowerCase() === selection.toLowerCase())
    : []
  if (matches.length > 1) return answer('More than one meeting has this title. Select one in the calendar.')
  const named = matches[0]
  if (
    explicit &&
    !named &&
    !/^show .*\b(calendar|agenda|meetings|appointments|schedule|today|tomorrow|week|month|upcoming|next)\b/i.test(
      text,
    )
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
      const slot = requestedTime(move[2], date, durationMinutes(target))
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
  if (
    /\b(calendar|agenda|meetings|appointments|schedule|today|tomorrow|week|month|upcoming|next)\b/i.test(text)
  ) {
    chat.focus = undefined
    const query = text
      .trim()
      .replace(/[.?!]+$/, '')
      .toLowerCase()
    const period = query.match(/\b(today|tomorrow|(?:this|next) (?:week|month))\b/)?.[0]
    // Refuse unknown time or participant qualifiers instead of substituting today.
    const remainder = query
      .replace(period ?? '', '')
      .replace(/\bnext (meeting|appointment|call|event)\b/, '')
      .replace(/['’]s\b/g, '')
      .replace(
        /\b(list|show|what|when|is|are|on|my|the|me|do|i|have|for|meetings|appointments|events|agenda|schedule|calendar|upcoming|calls)\b/g,
        '',
      )
      .trim()
    if (remainder)
      return answer('Try “Show my upcoming meetings” or choose today, tomorrow, this week or next month.')
    const next = /\bnext (meeting|appointment|event|call)\b/i.test(query)
    const upcoming = next || /\bupcoming\b/i.test(query)
    const bounded = !!period
    let from = day
    let end = addDays(day, 1)
    if (period?.endsWith('week')) {
      from = startOfWeek(addDays(today, period === 'next week' ? 7 : 0), { weekStartsOn: 1 })
      end = addDays(from, 7)
    } else if (period?.endsWith('month')) {
      from = addMonths(startOfMonth(today), period === 'next month' ? 1 : 0)
      end = addMonths(from, 1)
    }
    const now = Date.now()
    const matches = active
      .filter((item) => {
        if (upcoming && time(item.start_at) <= now) return false
        if (upcoming && !bounded) return true
        return time(item.start_at) < +end && time(item.end_at) > +from
      })
      .sort((a, b) => time(a.start_at) - time(b.start_at))
    const list = next ? matches.slice(0, 1) : matches
    chat.focus = list.length === 1 ? list[0] : undefined
    trace('list_appointments', 'ok', `Found ${list.length} scheduled meetings.`)
    return answer(
      list.map((item) => `${when(item)} · ${item.title}`).join('\n') ||
        'No meetings scheduled for that period.',
    )
  }
  return answer('Try “What’s on my calendar today?” or “Book with Priya tomorrow at 10 AM”.')
}
