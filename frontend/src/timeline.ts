import { addDays, startOfDay } from 'date-fns'
import type { Meeting } from './types'

export const minute = (d: Date) => d.getHours() * 60 + d.getMinutes()

// The 24-hour wall-clock grid shares a time axis across the week. Each block
// must stay inside the day, including short events just before midnight.
export function dayBlocks(items: Meeting[], day: Date) {
  const midnight = startOfDay(day)
  const tomorrow = addDays(midnight, 1)
  const minHeight = 22 // minutes at the smallest CSS hour height
  const blocks = items
    .flatMap((item) => {
      const start = new Date(Math.max(Date.parse(item.start_at), +midnight))
      const end = new Date(Math.min(Date.parse(item.end_at), +tomorrow))
      if (end <= start) return []
      const from = Math.min(1440 - minHeight, minute(start))
      const until = +end === +tomorrow ? 1440 : minute(end)
      // When clocks repeat, the end label can precede the start. Give the
      // meeting its elapsed duration and show both UTC offsets in its label.
      const span = until > minute(start) ? until - from : (+end - +start) / 60_000
      const duration = Math.min(1440 - from, Math.max(minHeight, span))
      return [{ item, from, duration, end: from + duration, lane: 0, columns: 1 }]
    })
    .sort((a, b) => a.from - b.from || b.end - a.end || a.item.id.localeCompare(b.item.id))

  // Sweep starts and ends once. All blocks in a connected group share a
  // column width, including chains where the outer two never intersect.
  const ends = [...blocks].sort((a, b) => a.end - b.end)
  const available: number[] = []
  let first = 0,
    ended = 0,
    width = 0
  for (const [i, block] of blocks.entries()) {
    while (ended < i && ends[ended].end <= block.from) available.push(ends[ended++].lane)
    if (ended === i) {
      while (first < i) blocks[first++].columns = width
      width = 0
      available.length = 0
    }
    block.lane = available.pop() ?? width++
  }
  while (first < blocks.length) blocks[first++].columns = width
  return blocks
}

// Half-hour shortcuts appear only where the default meeting would fit. Use
// displayed extents so even a short block never covers its neighboring button.
export function openHalves(blocks: ReturnType<typeof dayBlocks>) {
  const open = Array<boolean>(48).fill(true)
  for (const { from, end } of blocks) {
    for (let i = Math.floor(from / 30); i < Math.ceil(end / 30); i++) open[i] = false
  }
  return open
}
