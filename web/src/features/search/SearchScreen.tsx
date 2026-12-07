import './search.css'

import { useQuery } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'

import type { Moment, SearchEpisode, SearchMode } from '@/api/client'
import { queries } from '@/api/queries'
import { Artwork } from '@/components/Artwork'
import { speakerName } from '@/features/transcript/model'
import { formatClock, formatDate } from '@/lib/format'

import { FilterSheet } from './FilterSheet'
import { chips, MODES, type SearchOptions } from './options'
import { addRecent, loadRecent } from './recent'

/** How long typing pauses before it searches. */
const DEBOUNCE_MS = 250
/** Episodes per page of results. */
const PAGE = 20

/**
 * The Search tab (docs/ui.md §4.3): one box over every transcript, by its words, its meaning
 * or both, maybe narrowed by filters; results grouped by episode, each moment opening the
 * episode at its time. The query and options live with the shell, so they're still there when
 * you come back from an episode.
 */
export function SearchScreen({
  query,
  onQuery,
  options,
  onOptions,
  onOpenMoment,
}: {
  query: string
  onQuery: (q: string) => void
  options: SearchOptions
  onOptions: (options: SearchOptions) => void
  onOpenMoment: (episodeId: number, t: number) => void
}) {
  const term = useDebounced(query.trim(), DEBOUNCE_MS)
  const search = { q: term, ...options }
  // More pages of the same search; a new one starts from one.
  const key = JSON.stringify(search)
  const [pages, setPages] = useState({ key, limit: PAGE })
  const limit = pages.key === key ? pages.limit : PAGE
  const results = useQuery(queries.search(search, limit))
  const feeds = useQuery(queries.feeds())
  const [filtering, setFiltering] = useState(false)
  const active = chips(options.filters, feeds.data ?? [])
  const setMode = (mode: SearchMode) => onOptions({ ...options, mode })
  const clearFilters = () => onOptions({ ...options, filters: {} })
  const [recent, setRecent] = useState(loadRecent)
  const box = useRef<HTMLInputElement>(null)

  useEffect(() => {
    // Ready to type when you open the tab, but not over results you came back to.
    if (box.current?.value === '') box.current.focus()
  }, [])

  const open = (episodeId: number, t: number) => {
    setRecent(addRecent(term))
    onOpenMoment(episodeId, t)
  }

  let body: React.ReactNode = null
  if (term === '') {
    body = recent.length > 0 && (
      <section className="recent" aria-label="Recent searches">
        <h2>Recent</h2>
        <ul>
          {recent.map((r) => (
            <li key={r}>
              <button type="button" className="recent-search" onClick={() => onQuery(r)}>
                {r}
              </button>
            </li>
          ))}
        </ul>
      </section>
    )
  } else if (results.isError) {
    body = (
      <p className="hint alert" role="alert">
        Couldn't search: {results.error.message}
      </p>
    )
  } else if (results.data === undefined) {
    body = <p className="loading">Loading</p>
  } else if (results.data.episodes.length === 0) {
    body = results.isPlaceholderData ? null : (
      <div className="no-results">
        <p className="hint">Nothing matched “{results.data.query}”.</p>
        {options.mode === 'exact' && (
          <p className="hint">
            Try{' '}
            <button type="button" className="link" onClick={() => setMode('meaning')}>
              Meaning
            </button>{' '}
            to find related passages.
          </p>
        )}
        {active.length > 0 && (
          <button type="button" className="btn" onClick={clearFilters}>
            Remove filters
          </button>
        )}
      </div>
    )
  } else {
    const data = results.data
    body = (
      <>
        {data.order === 'newest' && (
          <p className="hint">
            Those words are in most episodes, so the newest come first. Add a less common word to
            narrow it down.
          </p>
        )}
        <ol className="rows results" aria-busy={results.isPlaceholderData}>
          {data.episodes.map((e) => (
            <Result key={e.id} episode={e} onOpen={open} />
          ))}
        </ol>
        {data.more && (
          <button
            type="button"
            className="btn more"
            disabled={results.isFetching}
            onClick={() => setPages({ key, limit: limit + PAGE })}
          >
            More episodes
          </button>
        )}
      </>
    )
  }

  return (
    <section className="search">
      <input
        ref={box}
        className="search-box"
        type="search"
        enterKeyHint="search"
        aria-label="Search every transcript"
        placeholder="Search every transcript"
        value={query}
        onChange={(e) => onQuery(e.target.value)}
      />
      <div className="search-tools">
        <div className="segmented" role="group" aria-label="Find by">
          {MODES.map(({ mode, label }) => (
            <button
              key={mode}
              type="button"
              aria-pressed={options.mode === mode}
              onClick={() => setMode(mode)}
            >
              {label}
            </button>
          ))}
        </div>
        <button type="button" className="btn quiet small" onClick={() => setFiltering(true)}>
          Filters
        </button>
      </div>
      {active.length > 0 && (
        <ul className="chips" aria-label="Filters">
          {active.map((c) => (
            <li key={c.label}>
              <button
                type="button"
                className="chip"
                aria-label={`Remove filter: ${c.label}`}
                onClick={() => onOptions({ ...options, filters: c.without })}
              >
                {c.label}
                <span aria-hidden> ×</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {body}
      {filtering && (
        <FilterSheet
          filters={options.filters}
          onChange={(filters) => onOptions({ ...options, filters })}
          onClose={() => setFiltering(false)}
        />
      )}
    </section>
  )
}

function Result({
  episode,
  onOpen,
}: {
  episode: SearchEpisode
  onOpen: (episodeId: number, t: number) => void
}) {
  return (
    <li className="result">
      <div className="result-head">
        <Artwork sha={episode.artwork} size={48} />
        <div className="row-text">
          <span className="result-show">{episode.feed_title}</span>
          <span className="result-title">{episode.title ?? 'Untitled episode'}</span>
        </div>
        {episode.published_at && (
          <span className="result-date">{formatDate(episode.published_at)}</span>
        )}
      </div>
      <ul className="moments">
        {episode.moments.map((m) => (
          <li key={m.start}>
            <MomentRow moment={m} onOpen={() => onOpen(episode.id, m.start)} />
          </li>
        ))}
      </ul>
    </li>
  )
}

/** A matching line: its time, who says it, and the words around the match (docs/ui.md §4.3). */
function MomentRow({ moment, onOpen }: { moment: Moment; onOpen: () => void }) {
  const clock = formatClock(moment.start)
  const speaker = moment.speaker && speakerName(moment.speaker.label, [moment.speaker])
  const text = moment.snippet.map((p) => p.text).join('')
  return (
    <button
      type="button"
      className="moment"
      aria-label={`${speaker ? `${speaker.name}, ` : ''}${clock}: ${text}`}
      onClick={onOpen}
    >
      <span className="moment-head">
        <span className="moment-time">{clock}</span>
        {speaker && (
          <span className={speaker.guessed ? 'speaker guessed' : 'speaker'}>
            {speaker.name}
            {speaker.guessed && '?'}
          </span>
        )}
      </span>
      <q className="moment-text">
        {moment.snippet.map((p, k) =>
          p.hit ? (
            <mark key={k} className="hit">
              {p.text}
            </mark>
          ) : (
            p.text
          ),
        )}
      </q>
    </button>
  )
}

function useDebounced<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value)
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms)
    return () => clearTimeout(timer)
  }, [value, ms])
  return settled
}
