import './player.css'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useRef } from 'react'

import { api, type EpisodeDetail } from '@/api/client'
import { queries } from '@/api/queries'
import { Artwork } from '@/components/Artwork'
import { useToast } from '@/components/toast'
import { formatClock, formatDate, formatDuration } from '@/lib/format'

import { usePlayer } from './context'

/**
 * An episode (docs/ui.md §4.1). When it's the loaded episode this screen is the player: the
 * controls dock below it. `at` is a deep link's time (`/e/12?t=30`).
 */
export function EpisodeScreen({ id, at }: { id: number; at?: number | undefined }) {
  const detail = useQuery(queries.episode(id))
  const player = usePlayer()

  // A link to a moment loads the episode there, paused, unless something else is playing:
  // opening a link never interrupts what you're listening to (docs/ui.md §4.3).
  const linked = useRef(false)
  useEffect(() => {
    if (linked.current || !detail.data || at === undefined) return
    linked.current = true
    if (!player.playing) player.load(detail.data, { at })
  }, [detail.data, at, player])

  if (detail.isPending) return <p className="loading">Loading</p>
  if (detail.isError) return <p className="form-error">{detail.error.message}</p>
  return <Episode episode={detail.data} at={at} />
}

function Episode({ episode, at }: { episode: EpisodeDetail; at: number | undefined }) {
  const player = usePlayer()
  const current = player.episode?.id === episode.id
  const meta = [
    episode.published_at && formatDate(episode.published_at),
    episode.duration_s !== null && formatDuration(episode.duration_s),
  ].filter(Boolean)
  const saved = episode.playback
  const resumeAt = saved && !saved.finished && saved.position_s >= 1 ? saved.position_s : null

  return (
    <article className="episode">
      <header className="episode-head">
        <Artwork sha={episode.artwork} size={96} />
        <div className="episode-head-text">
          {episode.feed_title && <p className="row-note">{episode.feed_title}</p>}
          <h2>{episode.title ?? 'Untitled episode'}</h2>
          <p className="row-note">{meta.join(', ')}</p>
          <p className="row-note">
            <Stage episode={episode} />
          </p>
        </div>
      </header>

      <div className="show-actions">
        {current ? null : at !== undefined ? (
          <button
            type="button"
            className="btn primary"
            onClick={() => player.load(episode, { at, play: true })}
          >
            Play from {formatClock(at)}
          </button>
        ) : (
          <button
            type="button"
            className="btn primary"
            onClick={() => player.load(episode, { play: true })}
          >
            {resumeAt !== null ? `Resume from ${formatClock(resumeAt)}` : 'Play'}
          </button>
        )}
        <QueueButton episode={episode} />
        <PlayedButton episode={episode} />
      </div>

      {episode.chapters.length > 0 && (
        <section className="chapters" aria-label="Chapters">
          <h3>Chapters</h3>
          <ol>
            {episode.chapters.map((c, i) => {
              const next = episode.chapters[i + 1]
              const here =
                current &&
                player.time >= c.start &&
                (next === undefined || player.time < next.start)
              return (
                <li key={`${c.start}-${i}`}>
                  <button
                    type="button"
                    className="chapter"
                    aria-current={here ? 'true' : undefined}
                    onClick={() =>
                      current
                        ? player.seek(c.start)
                        : player.load(episode, { at: c.start, play: true })
                    }
                  >
                    <span className="stamp">{formatClock(c.start)}</span>
                    <span>{c.title || `Chapter ${i + 1}`}</span>
                  </button>
                </li>
              )
            })}
          </ol>
        </section>
      )}

      <section className="transcript-state">
        <p>No transcript yet. Transcripts arrive with transcription, in a later update.</p>
      </section>

      <ShowNotes html={episode.description} />
    </article>
  )
}

/** Where the episode's audio is: stored here, on its way, or streamed from the show. */
function Stage({ episode }: { episode: EpisodeDetail }) {
  if (episode.downloaded) return <>Downloaded</>
  if (episode.task === 'running') return <>Downloading</>
  if (episode.task === 'pending') return <>Queued for download</>
  if (episode.task === 'error' && episode.error)
    return <span className="alert">{episode.error}</span>
  return <>Plays from the show's site</>
}

function QueueButton({ episode }: { episode: EpisodeDetail }) {
  const client = useQueryClient()
  const toast = useToast()
  const change = useMutation({
    mutationFn: async (add: boolean) => {
      const queue = await client.query({ ...queries.queue(), staleTime: 0 })
      const ids = queue.map((q) => q.id).filter((qid) => qid !== episode.id)
      return api.setQueue(add ? [...ids, episode.id] : ids)
    },
    onSuccess: async (queue, add) => {
      client.setQueryData(queries.queue().queryKey, queue)
      toast(add ? 'Added to Up Next' : 'Removed from Up Next')
      await client.invalidateQueries(queries.episode(episode.id))
    },
  })
  const inQueue = change.isPending ? change.variables : episode.in_queue
  return (
    <button
      type="button"
      className="btn"
      disabled={change.isPending}
      onClick={() => change.mutate(!inQueue)}
    >
      {inQueue ? 'Remove from Up Next' : 'Add to Up Next'}
    </button>
  )
}

function PlayedButton({ episode }: { episode: EpisodeDetail }) {
  const client = useQueryClient()
  const finished = episode.playback?.finished ?? false
  const mark = useMutation({
    mutationFn: (played: boolean) =>
      api.savePlayback(episode.id, {
        position_s: played ? (episode.duration_s ?? 0) : 0,
        finished: played,
      }),
    onSuccess: async () => {
      await Promise.all([
        client.invalidateQueries(queries.episode(episode.id)),
        client.invalidateQueries(queries.feeds()),
        client.invalidateQueries(queries.feed(episode.feed_id)),
        client.invalidateQueries(queries.queue()),
      ])
    },
  })
  return (
    <button
      type="button"
      className="btn quiet"
      disabled={mark.isPending}
      onClick={() => mark.mutate(!finished)}
    >
      {finished ? 'Mark as unplayed' : 'Mark as played'}
    </button>
  )
}

/** The feed's show notes, as plain text: their markup is the host's, not ours. */
function ShowNotes({ html }: { html: string | null }) {
  const text = useMemo(() => {
    if (!html) return ''
    const doc = new DOMParser().parseFromString(html, 'text/html')
    for (const br of doc.querySelectorAll('br')) br.replaceWith('\n')
    for (const block of doc.querySelectorAll('p, li, div, h1, h2, h3, h4')) block.append('\n\n')
    return (doc.body.textContent ?? '').replace(/\n{3,}/g, '\n\n').trim()
  }, [html])
  if (!text) return null
  return (
    <details className="show-notes">
      <summary>Show notes</summary>
      <p>{text}</p>
    </details>
  )
}
