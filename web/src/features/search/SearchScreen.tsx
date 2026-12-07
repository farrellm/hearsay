import './search.css'

import { useQuery } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'

import type { Moment, SearchEpisode } from '@/api/client'
import { queries } from '@/api/queries'
import { Artwork } from '@/components/Artwork'
import { speakerName } from '@/features/transcript/model'
import { formatClock, formatDate } from '@/lib/format'

import { addRecent, loadRecent } from './recent'

/** How long typing pauses before it searches. */
const DEBOUNCE_MS = 250
/** Episodes per page of results. */
const PAGE = 20

/**
 * The Search tab (docs/ui.md §4.3): one box over every transcript, results grouped by episode,
 * each moment opening the episode at its time. The query lives with the shell, so it's still
 * there when you come back from an episode.
 */
export function SearchScreen({
  query,
  onQuery,
  onOpenMoment,
}: {
  query: string
  onQuery: (q: string) => void
  onOpenMoment: (episodeId: number, t: number) => void
}) {
  const term = useDebounced(query.trim(), DEBOUNCE_MS)
  // More pages of the same query; a new query starts from one.
  const [pages, setPages] = useState({ term, limit: PAGE })
  const limit = pages.term === term ? pages.limit : PAGE
  const results = useQuery(queries.search(term, limit))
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
      <p className="hint">Nothing matched “{results.data.query}”.</p>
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
            onClick={() => setPages({ term, limit: limit + PAGE })}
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
      {body}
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
