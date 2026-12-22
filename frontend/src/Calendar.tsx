import { useLayoutEffect, useRef, useState } from 'react'
import { addDays, addMonths, format, isSameDay, isSameMonth, isToday, subMonths } from 'date-fns'
import { Check, ChevronDown, ChevronLeft, ChevronRight, Plus } from 'lucide-react'
import { dayBlocks, minute, openHalves } from './timeline'
import { at, repeatedTime, dateKey, isOn, monthGrid, timeRange, nextSlot, type View } from './dates'
import type { Meeting, MeetingTarget } from './types'

export type Filter = 'mine' | 'invited' | 'cancelled'
export type Filters = Record<Filter, boolean>
const labels: Record<Filter, string> = { mine: 'My meetings', invited: 'Invitations', cancelled: 'Cancelled' }
export const category = (item: Meeting, me: string): Filter =>
  item.status === 'cancelled' ? 'cancelled' : item.organizer_id === me ? 'mine' : 'invited'
type Props = {
  days: Date[]
  date: Date
  view: View
  move: (date: Date) => void
  select: (date: Date) => void
  changeView: (view: View) => void
  open: (target: MeetingTarget) => void
  items: Meeting[]
  me: string
  now: Date
  reveal?: Date
}

export function MiniCalendar({ date, select, items }: Pick<Props, 'date' | 'select' | 'items'>) {
  const [month, setMonth] = useState(date)
  const dates = monthGrid(month)
  return (
    <section className="mini" aria-label="Date picker">
      <div className="mini-heading">
        <strong>{format(month, 'MMMM yyyy')}</strong>
        <button className="bare" aria-label="Previous month" onClick={() => setMonth(subMonths(month, 1))}>
          <ChevronLeft />
        </button>
        <button className="bare" aria-label="Next month" onClick={() => setMonth(addMonths(month, 1))}>
          <ChevronRight />
        </button>
      </div>
      <div className="mini-grid">
        {dates.slice(0, 7).map((d) => (
          <small key={dateKey(d)}>{format(d, 'EEEEE')}</small>
        ))}
        {dates.map((d) => (
          <button
            key={dateKey(d)}
            aria-label={format(d, 'EEEE, MMMM do yyyy')}
            aria-pressed={isSameDay(date, d)}
            onClick={() => {
              setMonth(d)
              select(d)
            }}
            data-current={isSameMonth(month, d)}
            data-today={isToday(d)}
          >
            {d.getDate()}
            {items.some((i) => isOn(i, d)) && <i />}
          </button>
        ))}
      </div>
    </section>
  )
}

export function CalendarFilters({ filters, change }: { filters: Filters; change: (v: Filters) => void }) {
  return (
    <section className="filters">
      <h3>My calendars</h3>
      {(Object.keys(labels) as Filter[]).map((f) => (
        <label className={f} key={f}>
          <input
            type="checkbox"
            checked={filters[f]}
            onChange={() => change({ ...filters, [f]: !filters[f] })}
          />
          <span>
            <Check size={13} strokeWidth={2.7} />
          </span>
          {labels[f]}
        </label>
      ))}
    </section>
  )
}

export function CalendarHead({
  date,
  days,
  move,
  view,
  changeView,
}: Pick<Props, 'date' | 'days' | 'move' | 'view' | 'changeView'>) {
  const step = (i: number) =>
    move(view === 'Month' ? addMonths(date, i) : addDays(date, view === 'Day' ? i : i * 7))
  const multi = view !== 'Month' && !isSameMonth(days[0], days[days.length - 1])
  const heading = multi
    ? format(days[0], 'MMM') + ' – ' + format(days[days.length - 1], 'MMM yyyy')
    : format(date, view === 'Day' ? 'MMM d, yyyy' : 'MMMM yyyy')
  return (
    <div className="cal-toolbar">
      <h1>{heading}</h1>
      <div className="cal-arrows">
        <button className="bare" aria-label="Previous period" onClick={() => step(-1)}>
          <ChevronLeft />
        </button>
        <button className="bare" aria-label="Next period" onClick={() => step(1)}>
          <ChevronRight />
        </button>
      </div>
      <button className="secondary today" onClick={() => move(new Date())}>
        Today
      </button>
      <label className="view-select secondary">
        <span>{view}</span>
        <ChevronDown size={14} />
        <select aria-label="Calendar view" value={view} onChange={(e) => changeView(e.target.value as View)}>
          {['Day', 'Work week', 'Week', 'Month'].map((v) => (
            <option key={v}>{v}</option>
          ))}
        </select>
      </label>
    </div>
  )
}

export function Faces({ item }: { item: Meeting }) {
  return (
    <span className="faces" aria-label={item.members.map((m) => m.name).join(', ')}>
      {item.members.slice(0, 3).map((m) => (
        <span key={m.id}>{m.name[0]}</span>
      ))}
      {item.members.length > 3 && <span>+{item.members.length - 3}</span>}
    </span>
  )
}

// Give each title its own row on phones, keeping every day of the week visible.
export function MobileAgenda({ days, items, select, open }: Props) {
  return (
    <section className="mobile-agenda" aria-label="Weekly agenda">
      {days.map((day) => {
        const list = items.filter((item) => isOn(item, day))
        return (
          <section className="agenda-date" key={dateKey(day)}>
            <button aria-label={'Open ' + format(day, 'EEEE d MMMM')} onClick={() => select(day)}>
              {format(day, 'EEE')}
              <span className="date-num" data-today={isToday(day)}>
                {day.getDate()}
              </span>
            </button>
            <div>
              {list.map((item) => (
                <button className="agenda-meeting" key={item.id} onClick={() => open({ item })}>
                  <strong>{item.title}</strong>
                  <small>
                    {timeRange(item)}
                    {item.status === 'cancelled' ? ' · Cancelled' : ''}
                  </small>
                </button>
              ))}
              <button
                className="agenda-add"
                aria-label={'Create meeting on ' + format(day, 'MMMM do')}
                onClick={() => open({ date: nextSlot(day, items) })}
              >
                <Plus size={14} />
                {list.length ? 'Add meeting' : 'Free day'}
              </button>
            </div>
          </section>
        )
      })}
    </section>
  )
}

function Month({ days, date, items, select, open, me }: Props) {
  return (
    <div className="month">
      {days.slice(0, 7).map((d) => (
        <div className="month-heading" key={dateKey(d)}>
          {format(d, 'EEE')}
        </div>
      ))}
      {days.map((d) => {
        const list = items.filter((i) => isOn(i, d))
        return (
          <div className="month-cell" key={dateKey(d)} data-outside={!isSameMonth(d, date)}>
            <button
              aria-label={'Show ' + format(d, 'MMMM do')}
              className="date-num"
              data-today={isToday(d)}
              onClick={() => select(d)}
            >
              {d.getDate()}
            </button>
            {list.length > 0 && (
              <button
                className="month-count"
                onClick={() => select(d)}
                aria-label={list.length + ' meetings on ' + format(d, 'MMMM do')}
              >
                {list.length}
              </button>
            )}
            {list.slice(0, 3).map((item) => (
              <button
                key={item.id}
                className={'month-entry ' + category(item, me)}
                onClick={() => open({ item })}
              >
                {item.title}
              </button>
            ))}
            {list.length > 3 && (
              <button className="more-items" onClick={() => select(d)}>
                +{list.length - 3} more
              </button>
            )}
          </div>
        )
      })}
    </div>
  )
}

const hours = Array.from({ length: 24 }, (_, i) => i)
const hourLabel = (h: number) => (h % 12 || 12) + (h < 12 ? ' AM' : ' PM')
export function Calendar(props: Props) {
  const { days, items, select, me, open, view, now } = props
  const area = useRef<HTMLDivElement>(null)
  const focus = days[0].getTime()
  const reveal = props.reveal
  useLayoutEffect(() => {
    const scroll = area.current
    if (!scroll) return
    const hour = scroll.scrollHeight / 24
    scroll.scrollTop = hour * 8.45
    if (reveal) {
      const start = (hour * minute(reveal)) / 60
      if (start < scroll.scrollTop || start + hour > scroll.scrollTop + scroll.clientHeight)
        scroll.scrollTop = Math.max(0, start - hour * 0.6)
    }
  }, [focus, view, reveal])
  if (view === 'Month') return <Month {...props} />
  const offset = format(days[0], 'xxx').replace(':00', '')
  const week = days.length > 5
  return (
    <section
      className={'timeline ' + (week ? 'full-week' : '')}
      style={{ '--columns': days.length } as React.CSSProperties}
      aria-label="Schedule"
    >
      <div className="day-heads time-grid">
        <span className="zone" title={Intl.DateTimeFormat().resolvedOptions().timeZone}>
          {offset === 'Z' ? 'UTC' : offset}
        </span>
        {days.map((d) => (
          <button key={dateKey(d)} aria-label={'Open ' + format(d, 'EEEE d MMMM')} onClick={() => select(d)}>
            {format(d, 'EEE')}{' '}
            <span className="date-num" data-today={isToday(d)}>
              {d.getDate()}
            </span>
          </button>
        ))}
      </div>
      <div className="scroll-hours" ref={area}>
        <div className="hour-grid time-grid">
          <div className="hour-labels">
            {hours.map((h) => (
              <span key={h}>{h > 0 && hourLabel(h)}</span>
            ))}
          </div>
          {days.map((d) => {
            const list = dayBlocks(items, d)
            const openSlots = openHalves(list)
            return (
              <div className="day-col" key={dateKey(d)}>
                {hours.map((h) => {
                  const first = at(d, h)
                  const second = at(d, h, 30)
                  const freeStart = openSlots[2 * h] && first > now
                  const freeEnd = openSlots[2 * h + 1] && second > now
                  const slot = freeStart ? first : second
                  const unavailable =
                    first.getHours() !== h || first.getMinutes() !== 0 || repeatedTime(first)
                  if (unavailable)
                    return (
                      <span
                        key={h}
                        className="hour-row clock-change"
                        title="Choose a time outside the clock change"
                      >
                        Clock change
                      </span>
                    )
                  return (
                    <div className="hour-row" key={h}>
                      {(freeStart || freeEnd) && (
                        <button
                          className={
                            'hour-button' + (freeStart && freeEnd ? '' : freeStart ? ' half' : ' half late')
                          }
                          aria-label={'Create meeting ' + format(slot, freeStart ? 'EEEE ha' : 'EEEE h:mma')}
                          onClick={() => open({ date: slot })}
                        >
                          <Plus size={16} />
                        </button>
                      )}
                    </div>
                  )
                })}
                {list.map(({ item, from, duration, lane, columns }) => {
                  const width = 100 / columns
                  return (
                    <button
                      key={item.id}
                      className={'time-block ' + category(item, me) + (duration <= 30 ? ' brief' : '')}
                      style={{
                        top: 'calc(' + from / 60 + ' * var(--hour) + 2px)',
                        height: 'calc(' + duration / 60 + ' * var(--hour) - 4px)',
                        left: 'calc(' + lane * width + '% + 3px)',
                        width: 'calc(' + width + '% - 6px)',
                      }}
                      title={item.title + ' · ' + timeRange(item)}
                      aria-label={item.title + ', ' + timeRange(item)}
                      onClick={() => open({ item })}
                    >
                      <strong>{item.title}</strong>
                      <small>
                        <span className="full-clock">{timeRange(item)}</span>
                        <span className="short-clock">{format(item.start_at, 'h:mm a')}</span>
                      </small>
                      {duration >= 60 && <Faces item={item} />}
                    </button>
                  )
                })}
                {isSameDay(d, now) && <div className="now-line" style={{ top: minute(now) / 14.4 + '%' }} />}
              </div>
            )
          })}
        </div>
      </div>
    </section>
  )
}
