// How a search finds moments and what it's narrowed to (docs/ui.md §4.3): the mode toggle and
// the filters. Kept with the shell, like the query, so they're there when you come back.

import type { FeedSummary, SearchFilters, SearchMode } from '@/api/client'

export interface SearchOptions {
  mode: SearchMode
  filters: SearchFilters
}

export const DEFAULT_OPTIONS: SearchOptions = { mode: 'both', filters: {} }

export const MODES: { mode: SearchMode; label: string }[] = [
  { mode: 'both', label: 'Both' },
  { mode: 'exact', label: 'Exact' },
  { mode: 'meaning', label: 'Meaning' },
]

/** An active filter, as a removable chip. */
export interface Chip {
  label: string
  /** The filters without this one. */
  without: SearchFilters
}

export function hasFilters(filters: SearchFilters): boolean {
  return chips(filters, []).length > 0
}

/** The active filters, one chip each; the date range is one chip. */
export function chips(filters: SearchFilters, feeds: FeedSummary[]): Chip[] {
  const { feed, from, to, speaker, ...rest } = filters
  const out: Chip[] = []
  if (feed !== undefined) {
    const title = feeds.find((f) => f.id === feed)?.title
    out.push({ label: title ?? 'One show', without: { ...rest, from, to, speaker } })
  }
  if (from || to) {
    const label =
      from && to
        ? `${formatDay(from)} – ${formatDay(to)}`
        : from
          ? `Since ${formatDay(from)}`
          : `Until ${formatDay(to ?? '')}`
    out.push({ label, without: { ...rest, feed, speaker } })
  }
  if (speaker) out.push({ label: speaker, without: { ...rest, feed, from, to } })
  return out
}

/** "Oct 28", or "Oct 28, 2024" in another year, for a `YYYY-MM-DD` date: that day wherever
 * you are, not midnight UTC. */
function formatDay(ymd: string, now: Date = new Date()): string {
  const [y = 0, m = 1, d = 1] = ymd.split('-').map(Number)
  const date = new Date(y, m - 1, d)
  return date.toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    ...(y === now.getFullYear() ? {} : { year: 'numeric' }),
  })
}
