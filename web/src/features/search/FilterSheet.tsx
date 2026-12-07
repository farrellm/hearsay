import { useQuery } from '@tanstack/react-query'
import { useId } from 'react'

import type { SearchFilters } from '@/api/client'
import { queries } from '@/api/queries'
import { Sheet } from '@/components/Sheet'

import { hasFilters } from './options'

/** Filters (docs/ui.md §4.3): a show, a date range and a speaker. Each change applies at
 * once, so the results behind the sheet follow. */
export function FilterSheet({
  filters,
  onChange,
  onClose,
}: {
  filters: SearchFilters
  onChange: (filters: SearchFilters) => void
  onClose: () => void
}) {
  const feeds = useQuery(queries.feeds())
  const speakers = useQuery(queries.speakers())
  const set = (change: SearchFilters) => onChange({ ...filters, ...change })
  const names = speakers.data ?? []
  const unnamed = speakers.isSuccess && names.length === 0
  const speakerId = useId()

  return (
    <Sheet title="Filters" onClose={onClose}>
      <div className="filters">
        <label className="field">
          <span>Show</span>
          <select
            value={filters.feed ?? ''}
            onChange={(e) =>
              set({ feed: e.target.value === '' ? undefined : Number(e.target.value) })
            }
          >
            <option value="">Every show</option>
            {(feeds.data ?? []).map((f) => (
              <option key={f.id} value={f.id}>
                {f.title ?? f.url}
              </option>
            ))}
          </select>
        </label>
        <div className="filter-dates">
          <label className="field">
            <span>Published from</span>
            <input
              type="date"
              value={filters.from ?? ''}
              max={filters.to}
              onChange={(e) => set({ from: e.target.value || undefined })}
            />
          </label>
          <label className="field">
            <span>To</span>
            <input
              type="date"
              value={filters.to ?? ''}
              min={filters.from}
              onChange={(e) => set({ to: e.target.value || undefined })}
            />
          </label>
        </div>
        <div className="field">
          <label htmlFor={speakerId}>Speaker</label>
          <select
            id={speakerId}
            value={filters.speaker ?? ''}
            disabled={unnamed && !filters.speaker}
            aria-describedby={unnamed ? `${speakerId}-note` : undefined}
            onChange={(e) => set({ speaker: e.target.value || undefined })}
          >
            <option value="">Anyone</option>
            {[...new Set([...names, ...(filters.speaker ? [filters.speaker] : [])])].map((n) => (
              <option key={n}>{n}</option>
            ))}
          </select>
          {unnamed && (
            <span id={`${speakerId}-note`} className="row-note wrap">
              No speaker has a name yet.
            </span>
          )}
        </div>
        {hasFilters(filters) && (
          <button type="button" className="btn" onClick={() => onChange({})}>
            Remove filters
          </button>
        )}
      </div>
    </Sheet>
  )
}
