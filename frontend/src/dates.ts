import {
  addDays,
  addMinutes,
  endOfMonth,
  endOfWeek,
  format,
  isSameDay,
  isWeekend,
  set,
  startOfDay,
  startOfMonth,
  startOfWeek,
  eachDayOfInterval,
} from 'date-fns'
import type { Meeting, Slot, User } from './types'

export type View = 'Day' | 'Work week' | 'Week' | 'Month'
export const zone = Intl.DateTimeFormat().resolvedOptions().timeZone
export const durationMinutes = (slot: Slot) => (Date.parse(slot.end_at) - Date.parse(slot.start_at)) / 60_000
export const at = (day: Date, hours: number, minutes = 0) => set(startOfDay(day), { hours, minutes })
export const dateKey = (date: Date) => format(date, 'yyyy-MM-dd')
export const monday = (date: Date) => startOfWeek(date, { weekStartsOn: 1 })
export const isOn = (item: Meeting, day: Date) =>
  new Date(item.start_at) < addDays(startOfDay(day), 1) && new Date(item.end_at) > startOfDay(day)

// Date's local constructor chooses the earlier occurrence of a repeated wall time.
export function repeatedTime(start: Date) {
  const shift = addDays(start, 1).getTimezoneOffset() - start.getTimezoneOffset()
  if (shift <= 0) return false
  const later = addMinutes(start, shift)
  return (
    isSameDay(start, later) &&
    start.getHours() === later.getHours() &&
    start.getMinutes() === later.getMinutes()
  )
}

export function detailedTimeRange(start: Date, end: Date) {
  const offset = start.getTimezoneOffset() === end.getTimezoneOffset() ? '' : ' xxx'
  return (
    format(start, 'h:mm a' + offset) +
    ' – ' +
    format(end, (isSameDay(start, end) ? '' : 'MMM d, ') + 'h:mm a' + offset)
  )
}

export function timeRange(item: Meeting) {
  const start = new Date(item.start_at),
    end = new Date(item.end_at)
  if (!isSameDay(start, end) || start.getTimezoneOffset() !== end.getTimezoneOffset())
    return detailedTimeRange(start, end)
  const clock = (d: Date) => format(d, d.getMinutes() ? 'h:mm' : 'h')
  const same = format(start, 'a') === format(end, 'a')
  return clock(start) + (same ? '' : format(start, ' a')) + ' – ' + clock(end) + format(end, ' a')
}

export function monthGrid(date: Date) {
  return eachDayOfInterval({
    start: monday(startOfMonth(date)),
    end: endOfWeek(endOfMonth(date), { weekStartsOn: 1 }),
  })
}

export function viewDays(date: Date, view: View) {
  if (view === 'Month') return monthGrid(date)
  if (view === 'Day') return [startOfDay(date)]
  const start = monday(date)
  return Array.from({ length: view === 'Work week' ? 5 : 7 }, (_, i) => addDays(start, i))
}

export const visibleView = (date: Date, v: View): View => (v === 'Work week' && isWeekend(date) ? 'Week' : v)

export function nextSlot(day: Date, items: Meeting[]) {
  const now = new Date()
  let start = at(day, 9)
  if (isSameDay(day, now) && start <= now) {
    start = addMinutes(at(day, now.getHours()), (1 + Math.floor(now.getMinutes() / 30)) * 30)
  }
  for (let i = 0; i < 48; i++) {
    if (
      !items.some(
        (m) =>
          m.status === 'scheduled' &&
          new Date(m.start_at) < addMinutes(start, 30) &&
          new Date(m.end_at) > start,
      )
    )
      break
    start = addMinutes(start, 30)
  }
  return start
}

export const people: User[] = ['Alice', 'Rahul', 'Priya', 'Sam'].map((name, i) => ({
  name,
  timezone: zone,
  id: '94d49b0d-e441-4aad-98b2-acb0d000000' + i,
}))

export function sampleWeek(now = new Date()): Meeting[] {
  const start = monday(now)
  const slots: [number, number, number, string, number[]][] = [
    [0, 9, 60, 'Team sync', [1, 2, 3]],
    [0, 11.5, 90, 'Roadmap', [0, 1, 2]],
    [0, 15.5, 60, '1:1 with Sam', [0, 3]],
    [1, 10.5, 75, 'Design review', [0, 2, 3]],
    [1, 14, 60, 'Hiring sync', [1, 3]],
    [2, 9, 60, 'Standup', [0, 1, 2]],
    [2, 12.5, 60, 'Lunch catch-up', [2]],
    [2, 15, 90, 'Sprint planning', [0, 1, 2, 3]],
    [3, 10.5, 90, 'Product sync', [1, 2]],
    [3, 14, 60, 'Research', [0, 2]],
    [4, 9.5, 60, 'Weekly review', [0, 1, 3]],
    [4, 13, 90, 'Team retro', [0, 1, 2, 3]],
    [4, 16, 45, 'Wrap-up', [3]],
    [5, 11, 60, 'Coffee', [0, 1]],
    [6, 14, 60, 'Weekly plan', [0, 2]],
  ]
  return slots.map(([d, hour, duration, title, ids], index) => {
    let time = at(addDays(start, d), Math.floor(hour), (hour % 1) * 60)
    if (isSameDay(time, addDays(now, 1)) && hour < 10.5 && hour + duration / 60 > 10) time = at(time, 8, 30)
    const members = [...new Set([...ids, 0])].map((i, pos) => ({
      ...people[i],
      role: pos === 0 ? ('organizer' as const) : ('required' as const),
    }))
    return {
      id: 'c1782704-fffe-4433-ac25-' + format(start, 'yyyyMMdd') + String(index).padStart(4, '0'),
      start_at: time.toISOString(),
      end_at: addMinutes(time, duration).toISOString(),
      title,
      status: 'scheduled' as const,
      timezone: zone,
      version: 1,
      members,
      organizer_id: members[0].id,
    }
  })
}
