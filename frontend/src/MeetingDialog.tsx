import { useLayoutEffect, useRef, useState } from 'react'
import { addMinutes, differenceInMinutes, format } from 'date-fns'
import {
  ArrowLeft,
  CalendarDays,
  Check,
  ChevronRight,
  Clock3,
  Globe2,
  History,
  LoaderCircle,
  Plus,
  Trash2,
  UserMinus,
  UsersRound,
  X,
} from 'lucide-react'
import type { DialogProps, GuestRole, HistoryEntry, HistoryPage, Meeting, Service, Slot, User } from './types'
import { dateKey, detailedTimeRange, repeatedTime, zone } from './dates'
import './meeting.css'

const localTime = (date: Date) => format(date, 'HH:mm')
const initials = (name: string) =>
  name
    .split(/\s+/)
    .slice(0, 2)
    .map((word) => word[0])
    .join('')
    .toUpperCase()
type Panel = 'create' | 'details' | 'move' | 'guests' | 'history' | 'cancel'
type MemberChange = (action: 'add' | 'remove' | 'update', id: string, role?: GuestRole) => void

function validateStart(start: Date, date: string, time: string) {
  if (isNaN(start.getTime()) || dateKey(start) !== date || localTime(start) !== time)
    throw new Error('Choose a valid date and time in your time zone.')
  if (start.getTime() <= Date.now()) throw new Error('Choose a future start time.')
  if (repeatedTime(start))
    throw new Error('That time occurs twice due to a clock change. Choose another time.')
}

function ScheduleForm({
  service,
  item,
  initial,
  busy,
  run,
  finish,
  back,
}: {
  service: Service
  item?: Meeting
  initial: Date
  busy: boolean
  run: (task: () => Promise<void>) => void
  finish: (result: Meeting) => void
  back: () => void
}) {
  const [title, setTitle] = useState(item?.title || '')
  const [date, setDate] = useState(dateKey(initial))
  const [time, setTime] = useState(localTime(initial))
  const [duration, setDuration] = useState(
    String(item ? Math.max(5, differenceInMinutes(new Date(item.end_at), initial)) : 30),
  )
  const [guests, setGuests] = useState(
    item?.members.filter((person) => person.role !== 'organizer').map((person) => person.id) || [],
  )
  const [free, setFree] = useState<boolean>()
  const start = new Date(date + 'T' + time)
  const minutes = Number(duration)
  const valid = !isNaN(start.getTime()) && Number.isInteger(minutes) && minutes >= 5 && minutes <= 480
  const end = valid ? addMinutes(start, minutes) : null
  // The availability endpoint includes this meeting. A partially overlapping move
  // must use the scheduler's atomic reschedule check to avoid a false conflict.
  const overlap = item && end && new Date(item.start_at) < end && new Date(item.end_at) > start
  const candidates = service.users.filter((person) => person.id !== service.me.id)
  const toggle = (id: string) => {
    setFree(undefined)
    setGuests(guests.includes(id) ? guests.filter((value) => id !== value) : [...guests, id])
  }

  function submit(check: boolean) {
    run(async () => {
      validateStart(start, date, time)
      if (!end) throw new Error('Choose a duration between 5 and 480 minutes.')
      const slot: Slot = { start_at: start.toISOString(), end_at: end.toISOString(), timezone: zone }
      if (check) {
        setFree(await service.available(slot, guests))
      } else if (item) {
        if (new Date(item.start_at).getTime() === +start && new Date(item.end_at).getTime() === +end)
          throw new Error('Choose a new start time or duration.')
        finish(await service.reschedule(item, slot))
      } else {
        if (!title.trim()) throw new Error('Enter a meeting title.')
        finish(await service.book({ ...slot, title: title.trim(), member_ids: guests }))
      }
    })
  }

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault()
        submit(false)
      }}
    >
      <fieldset disabled={busy}>
        {item ? (
          <div className="md-subject">{item.title}</div>
        ) : (
          <label>
            Meeting title
            <input
              type="text"
              placeholder="Add a title"
              value={title}
              required
              maxLength={160}
              onChange={(event) => setTitle(event.target.value)}
            />
          </label>
        )}
        <div className="md-time-fields">
          <label>
            Date
            <input
              type="date"
              required
              min={dateKey(new Date())}
              value={date}
              onChange={(event) => {
                setDate(event.target.value)
                setFree(undefined)
              }}
            />
          </label>
          <label>
            Start time
            <input
              type="time"
              required
              value={time}
              onChange={(event) => {
                setTime(event.target.value)
                setFree(undefined)
              }}
            />
          </label>
          <label>
            Duration
            <span className="md-minutes">
              <input
                type="number"
                min={5}
                max={480}
                step={1}
                required
                value={duration}
                onChange={(event) => {
                  setDuration(event.target.value)
                  setFree(undefined)
                }}
              />
              <span aria-hidden="true">min</span>
            </span>
          </label>
        </div>
        <div className="md-zone">
          <Globe2 size={14} />
          {zone.replaceAll('_', ' ')}
          {end && <span>{detailedTimeRange(start, end)}</span>}
        </div>
        {!item && candidates.length > 0 && (
          <div className="md-guest-options" role="group" aria-label="Guests">
            <span className="md-label">Guests</span>
            <div className="md-choices">
              {candidates.map((person) => (
                <button
                  type="button"
                  key={person.id}
                  aria-pressed={guests.includes(person.id)}
                  onClick={() => toggle(person.id)}
                >
                  {guests.includes(person.id) ? <Check size={15} /> : <Plus size={15} />}
                  {person.name}
                </button>
              ))}
            </div>
          </div>
        )}
        {overlap ? (
          <div className="md-note">Saving will check for conflicts with other meetings.</div>
        ) : (
          <div className="md-check">
            <button type="button" className="md-link" onClick={() => submit(true)}>
              <CalendarDays size={16} />
              Check availability
            </button>
            <span role="status">
              {free === true ? 'Everyone is free' : free === false ? 'Time unavailable' : ''}
            </span>
          </div>
        )}
        <footer>
          <button type="button" onClick={back}>
            {item ? 'Back' : 'Cancel'}
          </button>
          <button type="submit" className="md-solid">
            {item ? 'Save changes' : 'Create meeting'}
          </button>
        </footer>
      </fieldset>
    </form>
  )
}

function People({
  service,
  item,
  change,
  busy,
}: {
  service: Service
  item: Meeting
  change?: MemberChange
  busy: boolean
}) {
  const [remove, setRemove] = useState<string>()
  const [roles, setRoles] = useState<Record<string, GuestRole>>({})
  const candidates = service.users.filter((user) => !item.members.some((person) => person.id === user.id))
  const personLabel = (person: Pick<User, 'id' | 'name'>) => (
    <>
      <span className="md-initials" aria-hidden="true">
        {initials(person.name)}
      </span>
      <span className="md-name">
        {person.name}
        {person.id === service.me.id && ' (you)'}
      </span>
    </>
  )
  return (
    <div className="md-people">
      {item.members.map((person) => (
        <div className="md-person" key={person.id}>
          {personLabel(person)}
          {!change || person.role === 'organizer' ? (
            <span className="md-role">{person.role}</span>
          ) : remove === person.id ? (
            <>
              <button disabled={busy} onClick={() => setRemove(undefined)}>
                Keep
              </button>
              <button disabled={busy} className="md-solid" onClick={() => change('remove', person.id)}>
                Remove
              </button>
            </>
          ) : (
            <>
              <select
                aria-label={person.name + ' attendance'}
                disabled={busy}
                value={person.role}
                onChange={(event) => change('update', person.id, event.target.value as GuestRole)}
              >
                <option value="required">Required</option>
                <option value="optional">Optional</option>
              </select>
              <button
                disabled={busy}
                className="md-icon"
                aria-label={'Remove ' + person.name}
                onClick={() => setRemove(person.id)}
              >
                <UserMinus size={17} />
              </button>
            </>
          )}
        </div>
      ))}
      {change && candidates.length > 0 && (
        <>
          <div className="md-label md-invite">Add guests</div>
          {candidates.map((person) => (
            <div className="md-person" key={person.id}>
              {personLabel(person)}
              <select
                aria-label={person.name + ' attendance'}
                disabled={busy}
                value={roles[person.id] || 'required'}
                onChange={(event) => setRoles({ ...roles, [person.id]: event.target.value as GuestRole })}
              >
                <option value="required">Required</option>
                <option value="optional">Optional</option>
              </select>
              <button
                disabled={busy}
                className="md-icon"
                aria-label={'Add ' + person.name}
                onClick={() => {
                  setRemove(undefined)
                  change('add', person.id, roles[person.id] || 'required')
                }}
              >
                <Plus size={18} />
              </button>
            </div>
          ))}
        </>
      )}
    </div>
  )
}

function ChangeList({ events, service }: { events: HistoryEntry[]; service: Service }) {
  const titles: Record<string, string> = {
    book_appointment: 'Meeting created',
    cancel_appointment: 'Meeting cancelled',
    reschedule_appointment: 'Meeting rescheduled',
    add_meeting_member: 'Guest added',
    update_meeting_member: 'Guest role updated',
    remove_meeting_member: 'Guest removed',
  }
  return (
    <ol className="md-history">
      {events.map((entry) => {
        const actor = service.users.find((person) => person.id === entry.actor_id)?.name
        const guest = service.users.find((person) => person.id === entry.changes.user_id)?.name
        return (
          <li key={entry.version}>
            <span className="md-version">v{entry.version}</span>
            <div>
              <div>
                {titles[entry.tool] || 'Meeting updated'}
                {guest && ' · ' + guest}
              </div>
              <div className="md-note">
                {actor && actor + ' · '}
                {format(new Date(entry.created_at), 'MMM d, yyyy · h:mm a')}
              </div>
            </div>
          </li>
        )
      })}
      {!events.length && <li>No changes recorded.</li>}
    </ol>
  )
}

export function MeetingDialog({ service, target, onClose, onChange }: DialogProps) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [item, setItem] = useState('item' in target ? target.item : undefined)
  const [panel, setPanel] = useState<Panel>(item ? 'details' : 'create')
  const [history, setHistory] = useState<HistoryPage>({ events: [], next_before_version: null })
  const beforeVersion = history.next_before_version
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const start = 'date' in target ? target.date : new Date(target.item.start_at)
  const past = +start <= Date.now()
  const canEdit = item?.organizer_id === service.me.id && item.status === 'scheduled' && !past
  const heading = {
    create: 'New meeting',
    move: 'Reschedule meeting',
    details: item?.title,
    history: 'Meeting history',
    guests: 'Manage guests',
    cancel: 'Cancel meeting?',
  }[panel]

  useLayoutEffect(() => {
    const node = dialog.current!
    node.showModal()
    return () => node.close()
  }, [])

  useLayoutEffect(() => {
    const root = dialog.current!
    const focus = root.querySelector<HTMLElement>(panel === 'create' ? 'input[type=text]' : 'h2')
    focus?.focus()
    root.scrollTop = 0
  }, [panel])

  useLayoutEffect(() => {
    if (error) dialog.current?.querySelector('[role="alert"]')?.scrollIntoView({ block: 'nearest' })
  }, [error])

  function go(next: Panel) {
    setError('')
    setPanel(next)
  }

  async function run(task: () => Promise<void>) {
    if (busy) return
    setError('')
    setBusy(true)
    try {
      await task()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'The request failed. Check your calendar.')
    } finally {
      setBusy(false)
    }
  }

  function finish(meeting: Meeting) {
    onChange(meeting)
    onClose()
  }

  function loadHistory(meeting: Meeting, before?: number) {
    return run(async () => {
      const page = await service.history(meeting, before)
      setHistory(before === undefined ? page : { ...page, events: [...history.events, ...page.events] })
      go('history')
    })
  }

  const details = panel === 'details'
  const back = () => (item && !details ? go('details') : onClose())

  return (
    <dialog
      ref={dialog}
      aria-labelledby="md-heading"
      className="meeting-dialog"
      aria-busy={busy}
      onChange={() => setError('')}
      onCancel={(event) => {
        event.preventDefault()
        if (!busy) back()
      }}
      onClick={(event) => {
        if (event.currentTarget === event.target && !busy) onClose()
      }}
    >
      <div className="md-sheet">
        <header>
          {item && !details && (
            <button className="md-icon" onClick={back} disabled={busy} aria-label="Back to meeting">
              <ArrowLeft size={18} />
            </button>
          )}
          <h2 id="md-heading" tabIndex={-1}>
            {heading}
          </h2>
          <button className="md-icon" disabled={busy} onClick={onClose} aria-label="Close dialog">
            <X size={19} />
          </button>
        </header>
        {(panel === 'create' || panel === 'move') && (
          <ScheduleForm
            service={service}
            item={item}
            initial={start}
            busy={busy}
            run={run}
            finish={finish}
            back={back}
          />
        )}
        {item && (details || panel === 'cancel') && (
          <>
            {panel === 'cancel' && <div className="md-subject">{item.title}</div>}
            <div className="md-overview">
              <div>
                <CalendarDays size={16} />
                {format(start, 'EEEE, MMMM d, yyyy')}
              </div>
              <div>
                <Clock3 size={16} />
                {detailedTimeRange(start, new Date(item.end_at))}
              </div>
              <div>
                <Globe2 size={16} />
                {zone.replaceAll('_', ' ')}
              </div>
            </div>
            {details ? (
              <>
                <div className="md-section">
                  <span className="md-label">
                    <UsersRound size={16} />
                    Attendees ({item.members.length})
                  </span>
                  {canEdit && (
                    <button className="md-link" disabled={busy} onClick={() => go('guests')}>
                      Manage guests
                    </button>
                  )}
                </div>
                <People service={service} item={item} busy={busy} />
                <button className="md-timeline" disabled={busy} onClick={() => loadHistory(item)}>
                  <History size={16} />
                  Meeting history
                  <ChevronRight size={16} />
                </button>
                {canEdit ? (
                  <footer>
                    <button onClick={() => go('cancel')} disabled={busy}>
                      Cancel meeting
                    </button>
                    <button className="md-solid" disabled={busy} onClick={() => go('move')}>
                      Reschedule
                    </button>
                  </footer>
                ) : (
                  <div className="md-note">
                    {item.status === 'cancelled'
                      ? 'This meeting was cancelled.'
                      : past
                        ? 'This meeting has already started.'
                        : 'Only the organizer can change this meeting.'}
                  </div>
                )}
              </>
            ) : (
              <>
                <p>This will release the time for everyone. You cannot undo this cancellation.</p>
                <footer>
                  <button disabled={busy} onClick={back}>
                    Keep meeting
                  </button>
                  <button
                    className="md-solid"
                    disabled={busy}
                    onClick={() => run(async () => finish(await service.cancel(item)))}
                  >
                    <Trash2 size={15} />
                    Cancel meeting
                  </button>
                </footer>
              </>
            )}
          </>
        )}
        {item && panel === 'guests' && (
          <>
            <div className="md-subject">{item.title}</div>
            <div className="md-note">Changes save immediately. Optional guests also reserve this time.</div>
            <People
              item={item}
              service={service}
              busy={busy}
              change={(...args) =>
                run(async () => {
                  const saved = await service.changeMember(item, ...args)
                  setItem(saved)
                  onChange(saved)
                })
              }
            />
            <footer>
              <button className="md-solid" disabled={busy} onClick={back}>
                Done
              </button>
            </footer>
          </>
        )}
        {item && panel === 'history' && (
          <>
            <ChangeList events={history.events} service={service} />
            {beforeVersion !== null && (
              <button disabled={busy} onClick={() => loadHistory(item, beforeVersion)}>
                Load older changes
              </button>
            )}
          </>
        )}
        {busy && (
          <div className="md-loading" aria-live="polite">
            <LoaderCircle size={15} />
            Working…
          </div>
        )}
        {error && <p role="alert">{error}</p>}
      </div>
    </dialog>
  )
}

export default MeetingDialog
