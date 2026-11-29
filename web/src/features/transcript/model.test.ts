import { describe, expect, it } from 'vitest'

import type { Transcript } from '@/api/client'

import { buildRows, findAll, fold, locate, pieces, speakerName } from './model'

function transcript(segments: Transcript['segments']): Transcript {
  return { language: 'en', duration_s: 200, speakers: ['S0', 'S1'], segments }
}

const words = (text: string, start: number, step = 0.5) =>
  text.split(' ').map((w, k) => ({ w, s: start + k * step, e: start + k * step + step * 0.8 }))

describe('buildRows', () => {
  it('finds the stripped words again in the text', () => {
    const [row] = buildRows(
      transcript([
        {
          i: 0,
          start: 1,
          end: 3,
          speaker: 'S0',
          text: 'A great three-part series.',
          // As the worker writes them: "three -part" were two words with no space between.
          words: [
            { w: 'A', s: 1, e: 1.1 },
            { w: 'great', s: 1.2, e: 1.5 },
            { w: 'three', s: 1.6, e: 1.9 },
            { w: '-part', s: 1.9, e: 2.2 },
            { w: 'series.', s: 2.3, e: 2.9 },
          ],
        },
      ]),
    )
    expect(row?.text).toBe('A great three-part series.')
    expect(row?.words.map((w) => row.text.slice(w.from, w.to))).toEqual([
      'A',
      'great',
      'three',
      '-part',
      'series.',
    ])
  })

  it("joins the words with spaces when they aren't in the text", () => {
    const [row] = buildRows(
      transcript([{ i: 0, start: 0, end: 1, text: 'Something else', words: words('Hi there', 0) }]),
    )
    expect(row?.text).toBe('Hi there')
    expect(row?.words.map((w) => [w.from, w.to])).toEqual([
      [0, 2],
      [3, 8],
    ])
  })

  it('marks turns, and a time at each turn and each new minute', () => {
    const rows = buildRows(
      transcript([
        { i: 0, start: 2, end: 5, speaker: 'S0', text: 'One.' },
        { i: 1, start: 6, end: 9, speaker: 'S0', text: 'Two.' },
        { i: 2, start: 58, end: 61, speaker: 'S0', text: 'Three.' },
        { i: 3, start: 62, end: 70, speaker: 'S0', text: 'Four.' },
        { i: 4, start: 71, end: 80, speaker: 'S1', text: 'Five.' },
        { i: 5, start: 81, end: 90, speaker: 'S1', text: 'Six.' },
      ]),
    )
    expect(rows.map((r) => r.turn)).toEqual([true, false, false, false, true, false])
    expect(rows.map((r) => r.stamp)).toEqual([true, false, false, true, true, false])
  })
})

describe('locate', () => {
  const rows = buildRows(
    transcript([
      { i: 0, start: 10, end: 12, text: 'a b c', words: words('a b c', 10) },
      { i: 1, start: 20, end: 22, text: 'd e', words: words('d e', 20) },
    ]),
  )

  it('finds the row and word being heard', () => {
    expect(locate(rows, 5)).toEqual({ row: -1, word: -1 })
    expect(locate(rows, 10)).toEqual({ row: 0, word: 0 })
    expect(locate(rows, 11.1)).toEqual({ row: 0, word: 2 })
    expect(locate(rows, 20.6)).toEqual({ row: 1, word: 1 })
  })

  it('holds a word over a short gap, and lets go in a long one', () => {
    expect(locate(rows, 10.45)).toEqual({ row: 0, word: 0 })
    // The row stays until the next starts; its last word doesn't.
    expect(locate(rows, 15)).toEqual({ row: 0, word: -1 })
  })
})

describe('find', () => {
  it('ignores case, accents and curly quotes, keeping positions', () => {
    expect(fold('Café “Ça” Don’t')).toBe('cafe "ca" don\'t')
    expect(fold('Café').length).toBe(4)
    const folded = ['The café, the CAFE.', 'nothing', "isn't"].map(fold)
    expect(findAll(folded, 'cafe')).toEqual([
      { row: 0, from: 4, to: 8 },
      { row: 0, from: 14, to: 18 },
    ])
    expect(findAll(folded, 'isn’t')).toEqual([{ row: 2, from: 0, to: 5 }])
    expect(findAll(folded, '  ')).toEqual([])
  })

  it('cuts a row at its words and its matches', () => {
    const [row] = buildRows(
      transcript([
        {
          i: 0,
          start: 0,
          end: 2,
          text: 'not without storage',
          words: words('not without storage', 0),
        },
      ]),
    )
    if (!row) throw new Error('no row')
    const cut = pieces(row, [{ from: 4, to: 15, current: true }])
    expect(cut.map((p) => [row.text.slice(p.from, p.to), p.word, p.match])).toEqual([
      ['not', 0, null],
      [' ', -1, null],
      ['without', 1, 'current'],
      [' ', -1, 'current'],
      ['sto', 2, 'current'],
      ['rage', 2, null],
    ])
  })
})

describe('speakerName', () => {
  it('uses a name when there is one, and numbers the rest from 1', () => {
    const speakers = [
      { label: 'S0', name: 'Dana', guessed: false },
      { label: 'S1', name: 'Marcus', guessed: true },
      { label: 'S2', name: null, guessed: true },
    ]
    expect(speakerName('S0', speakers)).toEqual({ name: 'Dana', guessed: false })
    expect(speakerName('S1', speakers)).toEqual({ name: 'Marcus', guessed: true })
    expect(speakerName('S2', speakers)).toEqual({ name: 'Speaker 3', guessed: false })
    expect(speakerName('S9', [])).toEqual({ name: 'Speaker 10', guessed: false })
  })
})
