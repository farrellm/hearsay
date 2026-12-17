import './player.css'

import { useQuery } from '@tanstack/react-query'
import { type ReactNode, useEffect, useMemo, useRef } from 'react'

import type { EpisodeDetail, MentionKind } from '@/api/client'
import { queries } from '@/api/queries'
import { Artwork } from '@/components/Artwork'
import { mentionCount, mentionText } from '@/features/books/mention'
import { formatWhen } from '@/features/session/model'
import { Transcript } from '@/features/transcript/Transcript'
import { formatClock, formatDate, formatDuration, formatRough } from '@/lib/format'

import { usePlayedChange, useQueueChange, useRedownload, useTranscribeNow } from './actions'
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

      {episode.transcript !== null && <LaterStageError episode={episode} />}

      <div className="show-actions">
        {current ? null : episode.file_gone ? (
          <p className="row-note alert wrap" role="alert">
            This file is no longer in the folder.
          </p>
        ) : at !== undefined ? (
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

      {episode.summary && (
        <details className="episode-summary">
          <summary>Summary</summary>
          <p>{episode.summary}</p>
        </details>
      )}

      {episode.chapters.length > 0 && (
        <section className="chapters" aria-label="Chapters">
          <h3>Chapters</h3>
          {episode.chapters_generated && (
            <p className="row-note">Found in the transcript; the show gives none.</p>
          )}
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

      {episode.transcript !== null && <Mentions episode={episode} />}

      <ShowNotes html={episode.description} />

      {episode.transcript !== null && <OffsetNote episode={episode} />}

      {episode.transcript !== null ? (
        <Transcript
          episode={episode}
          version={episode.transcript.version}
          speakers={episode.transcript.speakers}
          at={at}
        />
      ) : (
        <TranscriptState episode={episode} />
      )}
    </article>
  )
}

/** States of an episode whose transcript is in the search index. */
const SEARCHABLE = new Set(['indexed', 'extracted'])

/** Whether the episode's audio is being downloaded, or waits to be. */
function downloading(episode: EpisodeDetail): 'running' | 'pending' | null {
  if (episode.downloaded || episode.stage !== 'download') return null
  return episode.task === 'running' || episode.task === 'pending' ? episode.task : null
}

/** The stage pills (docs/ui.md §4.1): what's done so far, and where the audio plays from (a
 * played episode's audio may have been deleted since it was transcribed: design.md §7.3). */
function Stage({ episode }: { episode: EpisodeDetail }) {
  const download = downloading(episode)
  return (
    <>
      {episode.downloaded
        ? '✓ Downloaded'
        : download === 'running'
          ? 'Downloading'
          : download === 'pending'
            ? 'Queued for download'
            : episode.source === 'folder'
              ? 'Plays from the folder'
              : "Plays from the show's site"}
      {episode.transcript !== null && <>{'\u2003'}✓ Transcribed</>}
      {SEARCHABLE.has(episode.state) && <>{'\u2003'}✓ Searchable</>}
      {episode.state === 'extracted' && <>{'\u2003'}✓ Scanned</>}
    </>
  )
}

/** How far a copy's length may stray from the transcribed one's before lines may be off
 * (design.md §7.3). */
const OFFSET_TOLERANCE_S = 2

/** "38 s", "2 min". */
function formatGap(seconds: number): string {
  return seconds < 90 ? `${Math.round(seconds)} s` : formatDuration(seconds)
}

/**
 * The possibly-offset note (docs/ui.md §4.1): the copy playing isn't as long as the one that
 * was transcribed (a stream with other ads in it), so the lines may be off. Informational,
 * with Re-download while the audio isn't stored.
 */
function OffsetNote({ episode }: { episode: EpisodeDetail }) {
  const player = usePlayer()
  const redownload = useRedownload({ id: episode.id, feedId: episode.feed_id })
  const transcribed = episode.transcript?.duration_s ?? 0
  const playing = player.episode?.id === episode.id ? player.mediaDuration : null
  if (playing === null || transcribed <= 0) return null
  const gap = playing - transcribed
  if (Math.abs(gap) <= OFFSET_TOLERANCE_S) return null
  const download = downloading(episode)
  return (
    <p className="offset-note">
      This copy is {formatGap(Math.abs(gap))} {gap > 0 ? 'longer' : 'shorter'} than the one that was
      transcribed, so lines may be off.{' '}
      {download !== null ? (
        'Downloading the original.'
      ) : episode.downloaded ? null : (
        <button
          type="button"
          className="link"
          disabled={redownload.isPending}
          onClick={() => redownload.mutate()}
        >
          Download the original again
        </button>
      )}
      {redownload.isError && (
        <span role="alert"> Couldn't start the download: {redownload.error.message}</span>
      )}
    </p>
  )
}

/** What a stage's failure is called (as the server words a failure for good). */
const FAILED: Record<NonNullable<EpisodeDetail['stage']>, string> = {
  download: 'Download failed',
  prepare: "Couldn't prepare the audio",
  transcribe: 'Transcription failed',
  index: "Couldn't make it searchable",
  'extract:book': "Couldn't scan for mentions",
  'extract:media': "Couldn't scan for mentions",
  'extract:person': "Couldn't scan for mentions",
  'extract:link': "Couldn't scan for mentions",
  'extract:ad_segment': "Couldn't scan for ads",
  'extract:summary': "Couldn't summarize it",
}

/** A stage after transcription that failed for good (indexing, scanning), with Try again:
 * the transcript itself is fine. */
function LaterStageError({ episode }: { episode: EpisodeDetail }) {
  const retry = useTranscribeNow({ id: episode.id, feedId: episode.feed_id })
  if (episode.task !== 'error' || episode.stage === null) return null
  return (
    <section className="stage-error" aria-label="Problem">
      <p className="alert">{episode.error ?? FAILED[episode.stage]}</p>
      <button
        type="button"
        className="btn"
        disabled={retry.isPending}
        onClick={() => retry.mutate()}
      >
        Try again
      </button>
    </section>
  )
}

/** The kinds of mention, in the order the episode screen lists them. */
const KINDS: MentionKind[] = ['book', 'media', 'person', 'link']

/** What was found in this episode (docs/ui.md §4.1): books, films and such, people and links,
 * each collapsed to a count. Each mention opens its moment, as a chapter does. */
function Mentions({ episode }: { episode: EpisodeDetail }) {
  const mentions = useQuery(queries.mentions(episode.id))
  const player = usePlayer()
  const current = player.episode?.id === episode.id
  const speakers = episode.transcript?.speakers ?? []
  const all = mentions.data ?? []

  return KINDS.map((kind) => {
    const found = all.filter((m) => m.kind === kind)
    if (found.length === 0) return null
    return (
      <details key={kind} className="mentions">
        <summary>{mentionCount(kind, found)}</summary>
        <ol>
          {found.map((m) => {
            const { title, notes } = mentionText(m, speakers)
            return (
              <li key={m.id}>
                <button
                  type="button"
                  className="mention"
                  onClick={() =>
                    current ? player.seek(m.t) : player.load(episode, { at: m.t, play: true })
                  }
                >
                  <span className="stamp">{formatClock(m.t)}</span>
                  <span className="mention-body">
                    <span className="mention-title">{title}</span>
                    {notes.map((n) => (
                      <span key={n} className="row-note">
                        {n}
                      </span>
                    ))}
                    <q>{m.quote}</q>
                  </span>
                </button>
              </li>
            )
          })}
        </ol>
      </details>
    )
  })
}

/** Where an episode without a transcript is (docs/ui.md §4.1, "Episode not yet
 * transcribed"), with the next step to take. */
function TranscriptState({ episode }: { episode: EpisodeDetail }) {
  const transcribe = useTranscribeNow({ id: episode.id, feedId: episode.feed_id })
  const { stage, task, progress, session } = episode
  const now = (
    <button
      type="button"
      className="btn"
      disabled={transcribe.isPending}
      onClick={() => transcribe.mutate()}
    >
      Transcribe now
    </button>
  )
  const again = (
    <button
      type="button"
      className="btn"
      disabled={transcribe.isPending}
      onClick={() => transcribe.mutate()}
    >
      Try again
    </button>
  )
  let body: ReactNode

  if (task === 'error') {
    body = (
      <>
        <p className="alert">{episode.error ?? 'Transcription failed.'}</p>
        {again}
      </>
    )
  } else if (task === 'pending' && stage !== null && episode.last_error) {
    // Failed, and waiting to be tried again: Try again doesn't wait.
    body = (
      <>
        <p className="alert">
          {FAILED[stage]}: {episode.last_error}
        </p>
        <p>
          {episode.retry_at
            ? `Trying again at ${formatWhen(episode.retry_at)}.`
            : stage === 'transcribe'
              ? 'Trying again in the next session.'
              : 'Trying again now.'}
        </p>
        {again}
      </>
    )
  } else if (progress !== null) {
    const pct = Math.round(progress.progress * 100)
    body =
      progress.status === 'running' ? (
        <>
          <p>Transcribing, {pct}%</p>
          <div
            className="progress-line"
            role="progressbar"
            aria-label="Transcription"
            aria-valuenow={pct}
            aria-valuemin={0}
            aria-valuemax={100}
          >
            <span style={{ width: `${pct}%` }} />
          </div>
        </>
      ) : (
        <p>{progress.status === 'uploading' ? 'Sending the audio' : 'Next in the session'}</p>
      )
  } else if (task === 'pending' || task === 'running') {
    const doing =
      stage === 'download'
        ? task === 'running'
          ? 'Downloading.'
          : 'Waiting to download.'
        : stage === 'prepare'
          ? 'Preparing the audio.'
          : null
    if (!episode.now) {
      const ahead =
        episode.ahead_s !== null && episode.ahead_s > 0
          ? ` About ${formatRough(episode.ahead_s)} of audio is ahead of it.`
          : ''
      body = (
        <>
          <p>{doing ?? `Waiting for the next session.${ahead}`}</p>
          {now}
        </>
      )
    } else if (session?.error) {
      body = <p className="alert">{session.error}</p>
    } else if (session && session.state !== 'ended') {
      body = (
        <p>
          {doing ?? 'Starting a transcription session.'}
          {doing === null && session.step && <span className="row-note"> {session.step}…</span>}
        </p>
      )
    } else {
      body = <p>{doing ?? 'Starting a transcription session.'}</p>
    }
  } else {
    body = (
      <>
        <p>Not transcribed yet.</p>
        {now}
      </>
    )
  }
  return (
    <section className="transcript-state" aria-label="Transcript" aria-live="polite">
      {body}
    </section>
  )
}

function QueueButton({ episode }: { episode: EpisodeDetail }) {
  const change = useQueueChange(episode.id)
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
  const finished = episode.playback?.finished ?? false
  const mark = usePlayedChange({
    id: episode.id,
    feedId: episode.feed_id,
    durationS: episode.duration_s,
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
