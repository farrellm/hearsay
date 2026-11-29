// The transcript as the episode screen shows it (docs/ui.md §4.1): rows, where "now" is in
// them, and find-in-transcript. Pure functions, so they're tested without a DOM.

import type { Speaker, Transcript } from '@/api/client'

/** A word's time, and where it is in its row's text. */
interface WordSpan {
  s: number
  e: number
  from: number
  to: number
}

export interface Row {
  start: number
  end: number
  speaker: string | null
  /** The text as shown. Words are spans of it. */
  text: string
  words: WordSpan[]
  /** The first segment of a speaker's turn: it shows the speaker's name. */
  turn: boolean
  /** It shows its time in the gutter: at each turn, and the first segment of each minute. */
  stamp: boolean
}

/**
 * Rows from the worker's segments. The worker strips each word, so the words are found again in
 * the segment's text, which keeps how they were joined ("three-part", "D.C."). If they can't
 * be, the words are joined with spaces.
 */
export function buildRows(transcript: Transcript): Row[] {
  const rows: Row[] = []
  for (const seg of transcript.segments) {
    const prev = rows.at(-1)
    const speaker = seg.speaker ?? null
    const turn = prev === undefined || speaker !== prev.speaker
    const { text, words } = placeWords(seg.text, seg.words ?? [])
    rows.push({
      start: seg.start,
      end: seg.end,
      speaker,
      text,
      words,
      turn,
      stamp:
        prev === undefined || turn || Math.floor(seg.start / 60) !== Math.floor(prev.start / 60),
    })
  }
  return rows
}

function placeWords(
  text: string,
  words: NonNullable<Transcript['segments'][number]['words']>,
): { text: string; words: WordSpan[] } {
  const placed: WordSpan[] = []
  let at = 0
  for (const w of words) {
    const from = text.indexOf(w.w, at)
    // Only spaces may come between two words; anything else means this isn't that text.
    if (from < 0 || text.slice(at, from).trim() !== '') return joined(words)
    placed.push({ s: w.s, e: w.e, from, to: from + w.w.length })
    at = from + w.w.length
  }
  return { text, words: placed }
}

function joined(words: NonNullable<Transcript['segments'][number]['words']>) {
  let text = ''
  const placed: WordSpan[] = []
  for (const w of words) {
    if (text) text += ' '
    placed.push({ s: w.s, e: w.e, from: text.length, to: text.length + w.w.length })
    text += w.w
  }
  return { text, words: placed }
}

/** A word stays marked this long after it ends, over the short gaps between words. */
const WORD_HOLD_S = 0.25

/** Where `t` is: the row being heard (-1 before the first) and its word (-1 between words). */
export interface Now {
  row: number
  word: number
}

export const NOWHERE: Now = { row: -1, word: -1 }

export function locate(rows: Row[], t: number): Now {
  const row = lastAtOrBefore(rows, t, (r) => r.start)
  if (row < 0) return NOWHERE
  const words = rows[row]?.words ?? []
  let word = lastAtOrBefore(words, t, (w) => w.s)
  const w = words[word]
  if (w && t >= w.e + WORD_HOLD_S) word = -1
  return { row, word }
}

/** The index of the last item starting at or before `t` (items are in time order), or -1. */
function lastAtOrBefore<T>(items: T[], t: number, start: (item: T) => number): number {
  let lo = 0
  let hi = items.length
  while (lo < hi) {
    const mid = (lo + hi) >> 1
    if (start(items[mid] as T) <= t) lo = mid + 1
    else hi = mid
  }
  return lo - 1
}

/** A speaker as the transcript names them: their name, or "Speaker 1" for S0. */
export function speakerName(
  label: string,
  speakers: Speaker[],
): { name: string; guessed: boolean } {
  const known = speakers.find((s) => s.label === label)
  if (known?.name) return { name: known.name, guessed: known.guessed }
  const n = /^S(\d+)$/.exec(label)
  return { name: n ? `Speaker ${Number(n[1]) + 1}` : label, guessed: false }
}

// ── Find in transcript ──────────────────────────────────────────────────────────────────────

export interface Match {
  row: number
  from: number
  to: number
}

/**
 * Fold text for matching, one character for one character so positions carry over: case and
 * accents don't matter ("cafe" finds "Café"), nor curly against straight quotes.
 */
export function fold(text: string): string {
  let out = ''
  for (const ch of text) {
    const f = (QUOTES[ch] ?? ch.normalize('NFD').charAt(0)).toLowerCase()
    out += f.length === ch.length ? f : ch
  }
  return out
}

const QUOTES: Record<string, string> = { '‘': "'", '’': "'", '“': '"', '”': '"' }

/** Every place `query` occurs in the rows, in order. `folded` is each row's text, folded. */
export function findAll(folded: string[], query: string): Match[] {
  const q = fold(query.trim())
  if (!q) return []
  const matches: Match[] = []
  folded.forEach((text, row) => {
    for (let at = text.indexOf(q); at >= 0; at = text.indexOf(q, at + q.length))
      matches.push({ row, from: at, to: at + q.length })
  })
  return matches
}

/** A piece of a row's text: a word (`word` ≥ 0) or the space between, maybe inside a match. */
export interface Piece {
  from: number
  to: number
  word: number
  /** Inside a find match; `current` for the one find is on. */
  match: 'match' | 'current' | null
}

/** Cut a row's text at its words and at the find matches in it, so each can be styled. */
export function pieces(row: Row, marks: { from: number; to: number; current: boolean }[]): Piece[] {
  const cuts = new Set([0, row.text.length])
  for (const w of row.words) cuts.add(w.from).add(w.to)
  for (const m of marks) cuts.add(m.from).add(m.to)
  const at = [...cuts].toSorted((a, b) => a - b)
  const out: Piece[] = []
  let w = 0
  for (const [k, to] of at.entries()) {
    const from = at[k - 1]
    if (from === undefined) continue
    while ((row.words[w]?.to ?? Infinity) <= from) w++
    const word = row.words[w]
    const inWord = word !== undefined && word.from <= from && to <= word.to
    const mark = marks.find((m) => m.from <= from && to <= m.to)
    out.push({
      from,
      to,
      word: inWord ? w : -1,
      match: mark ? (mark.current ? 'current' : 'match') : null,
    })
  }
  return out
}
