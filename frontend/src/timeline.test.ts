import { expect, test } from 'vitest'
import { at, sampleWeek } from './dates'
import { dayBlocks } from './timeline'

const day = new Date(2030, 2, 4)
const fixture = sampleWeek(day)[0]
const meeting = (id: string, from: number, to: number) => ({
  ...fixture,
  id,
  start_at: at(day, 0, from).toISOString(),
  end_at: at(day, 0, to).toISOString(),
})

test('chains share a consistent width and non-overlapping events reuse lanes', () => {
  const blocks = dayBlocks(
    [meeting('c', 100, 160), meeting('a', 0, 60), meeting('d', 160, 220), meeting('b', 50, 110)],
    day,
  )
  expect(blocks.map((b) => [b.item.id, b.lane, b.columns])).toEqual([
    ['a', 0, 2],
    ['b', 1, 2],
    ['c', 0, 2],
    ['d', 0, 1],
  ])
})

test('five-minute meetings stay separate and the last block stays inside the day', () => {
  const blocks = dayBlocks(
    [meeting('a', 1430, 1435), meeting('b', 1435, 1440), meeting('c', 1440, 1450)],
    day,
  )
  expect(blocks).toHaveLength(2)
  expect(blocks[0].lane).not.toBe(blocks[1].lane)
  expect(Math.max(...blocks.map((b) => b.end))).toBe(1440)
})
