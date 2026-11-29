// What the GPU chip and the Session sheet say (docs/ui.md §4.6), from the server's status.

import type { SessionStatus } from '@/api/client'
import { formatDate, formatRough } from '@/lib/format'

export interface Chip {
  label: string
  /** In --alert: paused by the budget, or a failed session. */
  alert: boolean
  /** 0–1: the episode being transcribed, for the thin line under the label. */
  progress: number | null
}

function plain(label: string, progress: number | null = null): Chip {
  return { label, alert: false, progress }
}

/** The chip, or null when it's hidden (nothing waiting, nothing running). */
export function chip(s: SessionStatus): Chip | null {
  const row = s.session
  if (row) {
    if (row.state === 'starting') return plain('Starting session')
    if (row.state === 'stopping') return plain('Stopping session')
    if (s.waiting.episodes === 0) return plain('Session idle')
    const progress = s.current?.status === 'running' ? s.current.progress : 0
    return plain(`Transcribing ${s.done + 1} of ${s.done + s.waiting.episodes}`, progress)
  }
  if (s.error) return { label: 'Session failed', alert: true, progress: null }
  if (s.waiting.episodes === 0) return null
  if (s.paused) {
    return {
      label: s.paused === 'budget' ? 'Paused: budget' : 'Paused: reserve',
      alert: true,
      progress: null,
    }
  }
  return plain(`${waitingAmount(s.waiting)} waiting`)
}

/** "3 h", "40 min", or "2 episodes" when none of them gives a length. */
function waitingAmount(w: SessionStatus['waiting']): string {
  if (w.seconds > 0) return formatRough(w.seconds)
  return episodes(w.episodes)
}

export function episodes(n: number): string {
  return n === 1 ? '1 episode' : `${n} episodes`
}

/** A number of compute units: "0.4", "1.2", "14". */
export function unitCount(n: number): string {
  const rounded = n >= 10 ? Math.round(n) : Math.round(n * 10) / 10
  return String(rounded)
}

/** "1 unit", "1.2 units", "14 units", "under 0.1 units"; or another `noun`. */
export function units(n: number, noun = 'unit'): string {
  if (n > 0 && n < 0.05) return `under 0.1 ${noun}s`
  const count = unitCount(n)
  return count === '1' ? `1 ${noun}` : `${count} ${noun}s`
}

/** "9:40 pm" today; "Dec 1, 9:40 pm" another day. */
export function formatWhen(iso: string, now: Date = new Date()): string {
  const at = new Date(iso)
  const time = at
    .toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })
    .replace('AM', 'am')
    .replace('PM', 'pm')
  return at.toDateString() === now.toDateString() ? time : `${formatDate(iso, now)}, ${time}`
}

/** The sheet's heading. */
export function heading(s: SessionStatus): string {
  const row = s.session
  if (row?.state === 'starting') return 'Starting'
  if (row?.state === 'stopping') return 'Stopping'
  if (row) return s.waiting.episodes > 0 ? 'Transcribing' : 'Idle'
  if (s.error) return 'Session failed'
  if (s.paused && s.waiting.episodes > 0) return 'Paused'
  return 'Transcription'
}

/** When the next session starts on its own, for an idle sheet with work waiting. */
export function nextStart(s: SessionStatus): string | null {
  if (s.session || s.waiting.episodes === 0) return null
  const { budget, rules } = s
  if (s.paused === 'budget') {
    return `This month's budget is used up. Automatic sessions resume on ${formatDate(budget.resets_at)}.`
  }
  if (s.paused === 'reserve') {
    return `The account is below its reserve of ${budget.min_balance} compute units, so no session starts.`
  }
  if (rules.requested) return 'Starting as soon as the audio is ready.'
  if (rules.held_until) {
    return `You stopped the last session, so automatic sessions wait until ${formatWhen(rules.held_until)}.`
  }
  const when = rules.next_start ? `, or by ${formatWhen(rules.next_start)}` : ''
  return `Starts on its own when ${formatRough(rules.min_batch_minutes * 60)} is waiting${when}.`
}
