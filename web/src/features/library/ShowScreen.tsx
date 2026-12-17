import './library.css'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useId, useState } from 'react'

import { api, type EpisodeSummary, type Feed, type FeedChange, type Stage } from '@/api/client'
import { queries } from '@/api/queries'
import { Artwork } from '@/components/Artwork'
import { Sheet } from '@/components/Sheet'
import { SwipeRow } from '@/components/SwipeRow'
import { useToast } from '@/components/toast'
import { usePlayedChange, useQueueChange } from '@/features/player/actions'
import { formatDate, formatDuration } from '@/lib/format'

import { ShowNotifications } from './Notifications'

/** A show's page: its episodes, newest first or by name (docs/ui.md §4.2). */
export function ShowScreen({
  id,
  onGone,
  onOpenEpisode,
}: {
  id: number
  onGone: () => void
  onOpenEpisode: (id: number) => void
}) {
  const detail = useQuery(queries.feed(id))
  const client = useQueryClient()
  const [settings, setSettings] = useState(false)
  const refresh = useMutation({
    mutationFn: () => api.refreshFeed(id),
    onSettled: () => client.invalidateQueries(queries.feeds()),
  })

  if (detail.isPending) return <p className="loading">Loading</p>
  if (detail.isError) return <p className="form-error">{detail.error.message}</p>
  const { feed, episodes } = detail.data

  return (
    <>
      <section className="show-head">
        <Artwork sha={feed.artwork} size={96} />
        <div>
          <h2>{feed.title ?? feed.url}</h2>
          {feed.author && <p className="row-note">{feed.author}</p>}
          {feed.source === 'folder' && <p className="row-note">Folder · {folderName(feed.url)}</p>}
          <p className="row-note">
            {feed.policy === 'auto'
              ? 'New episodes are transcribed automatically'
              : 'Episodes are transcribed when you choose'}
          </p>
        </div>
      </section>
      <div className="show-actions">
        <button
          type="button"
          className="btn"
          disabled={refresh.isPending}
          onClick={() => refresh.mutate()}
        >
          {feed.source === 'folder'
            ? refresh.isPending
              ? 'Scanning…'
              : 'Rescan'
            : refresh.isPending
              ? 'Checking…'
              : 'Check for episodes'}
        </button>
        <button type="button" className="btn" onClick={() => setSettings(true)}>
          Show settings
        </button>
      </div>
      {feed.error && (
        <p className="feed-error" role="alert">
          Couldn't update this show: {feed.error}
        </p>
      )}
      {episodes.length === 0 ? (
        <p className="hint">
          {feed.source === 'folder'
            ? 'There are no audio files in this folder yet.'
            : 'This show has no episodes yet.'}
        </p>
      ) : (
        <ul className="rows">
          {episodes.map((e) => (
            <EpisodeRow
              key={e.id}
              episode={e}
              feedId={id}
              manual={feed.policy === 'manual'}
              onOpen={() => onOpenEpisode(e.id)}
            />
          ))}
        </ul>
      )}
      {settings && (
        <ShowSettings feed={feed} onClose={() => setSettings(false)} onUnsubscribed={onGone} />
      )}
    </>
  )
}

function EpisodeRow({
  episode,
  feedId,
  manual,
  onOpen,
}: {
  episode: EpisodeSummary
  feedId: number
  manual: boolean
  onOpen: () => void
}) {
  const client = useQueryClient()
  const transcribe = useMutation({
    mutationFn: () => api.process(episode.id),
    onSuccess: () => client.invalidateQueries(queries.feed(feedId)),
  })
  const meta = [
    episode.published_at && formatDate(episode.published_at),
    episode.duration_s !== null && formatDuration(episode.duration_s),
  ].filter(Boolean)
  const failed = episode.task === 'error'
  const queue = useQueueChange(episode.id)
  const played = usePlayedChange({ id: episode.id, feedId, durationS: episode.duration_s })

  return (
    <SwipeRow
      className={episode.finished ? 'row episode-row played' : 'row episode-row'}
      left={{ label: 'Add to Up Next', run: () => queue.mutate(true) }}
      right={{
        label: episode.finished ? 'Mark unplayed' : 'Mark played',
        run: () => played.mutate(!episode.finished),
      }}
    >
      <button type="button" className="row-text episode-open" onClick={onOpen}>
        <span className="row-title episode-title">{episode.title ?? 'Untitled episode'}</span>
        <span className="row-note">{meta.join(', ')}</span>
        {failed && episode.error && <span className="row-note alert wrap">{episode.error}</span>}
      </button>
      {failed ? (
        <button
          type="button"
          className="btn small"
          disabled={transcribe.isPending}
          onClick={() => transcribe.mutate()}
        >
          Try again
        </button>
      ) : manual && episode.task === null && episode.state === 'discovered' ? (
        <button
          type="button"
          className="btn small"
          disabled={transcribe.isPending}
          onClick={() => transcribe.mutate()}
        >
          Transcribe
        </button>
      ) : (
        <StateMark episode={episode} />
      )}
    </SwipeRow>
  )
}

const WORKING: Record<Stage, string> = {
  download: 'Downloading',
  prepare: 'Preparing',
  transcribe: 'Transcribing',
  index: 'Indexing',
  'extract:book': 'Scanning',
  'extract:media': 'Scanning',
  'extract:person': 'Scanning',
  'extract:link': 'Scanning',
  'extract:ad_segment': 'Scanning',
  'extract:summary': 'Summarizing',
}

/** One mark for where an episode is (docs/ui.md §4.2): nothing, hollow (downloaded), filled
 * (transcribed), or a ring (being worked on). A failure is the row's note and Try again. */
function StateMark({ episode }: { episode: EpisodeSummary }) {
  const { state, stage, task } = episode
  let kind: string | null = null
  let label = ''
  if (['transcribed', 'indexed', 'extracted'].includes(state))
    [kind, label] = ['done', 'Transcribed']
  else if (task === 'running') [kind, label] = ['working', WORKING[stage ?? 'download']]
  else if (task === 'pending')
    [kind, label] = ['working', stage === 'transcribe' ? 'Waiting' : 'Queued']
  else if (state !== 'discovered') [kind, label] = ['downloaded', 'Downloaded']
  if (kind === null) return null
  return <span className={`state-mark ${kind}`} role="img" aria-label={label} title={label} />
}

/** A folder show's folder, by its name: the last part of its `file://` URL. */
function folderName(url: string): string {
  const parts = decodeURIComponent(new URL(url).pathname).split('/').filter(Boolean)
  return parts.at(-1) ?? '/'
}

/** How long a played episode's audio is kept, unless a show keeps it forever (design.md §7.3). */
const DEFAULT_KEEP_DAYS = 30

function ShowSettings({
  feed,
  onClose,
  onUnsubscribed,
}: {
  feed: Feed
  onClose: () => void
  onUnsubscribed: () => void
}) {
  const client = useQueryClient()
  const toast = useToast()
  const [confirming, setConfirming] = useState(false)
  const update = useMutation({
    mutationFn: (change: FeedChange) => api.updateFeed(feed.id, change),
    onSettled: () => client.invalidateQueries(queries.feeds()),
  })
  const unsubscribe = useMutation({
    mutationFn: () => api.unsubscribe(feed.id),
    onSuccess: async () => {
      toast(`Unsubscribed from ${feed.title ?? 'the show'}`)
      client.removeQueries(queries.feed(feed.id))
      await client.invalidateQueries(queries.feeds())
      onUnsubscribed()
    },
  })
  const pending = update.isPending ? update.variables : undefined
  const policy = pending?.policy ?? feed.policy
  const diarize = pending?.diarize ?? feed.diarize
  const keepDays =
    pending && 'audio_keep_days' in pending ? pending.audio_keep_days : feed.audio_keep_days
  const order = pending?.episode_order ?? feed.episode_order

  return (
    <Sheet title="Show settings" onClose={onClose}>
      <fieldset>
        <legend>New episodes</legend>
        <label className="choice">
          <input
            type="radio"
            name="show-policy"
            checked={policy === 'auto'}
            onChange={() => update.mutate({ policy: 'auto' })}
          />
          <span>Transcribe automatically</span>
        </label>
        <label className="choice">
          <input
            type="radio"
            name="show-policy"
            checked={policy === 'manual'}
            onChange={() => update.mutate({ policy: 'manual' })}
          />
          <span>Only when I choose</span>
        </label>
      </fieldset>
      <fieldset>
        <legend>Speakers</legend>
        <label className="choice">
          <input
            type="checkbox"
            checked={diarize}
            onChange={(e) => update.mutate({ diarize: e.target.checked })}
          />
          <span>Tell speakers apart</span>
        </label>
        <p className="row-note wrap">Turn this off for shows with one voice.</p>
        {diarize && <DefaultNames feed={feed} />}
      </fieldset>
      <fieldset>
        <legend>Episodes</legend>
        <label className="choice">
          <input
            type="radio"
            name="show-order"
            checked={order === 'date'}
            onChange={() => update.mutate({ episode_order: 'date' })}
          />
          <span>By date, newest first</span>
        </label>
        <label className="choice">
          <input
            type="radio"
            name="show-order"
            checked={order === 'name'}
            onChange={() => update.mutate({ episode_order: 'name' })}
          />
          <span>By name, first to last</span>
        </label>
      </fieldset>
      <fieldset>
        <legend>Storage</legend>
        <label className="choice">
          <input
            type="radio"
            name="show-keep"
            checked={keepDays !== null}
            onChange={() => update.mutate({ audio_keep_days: DEFAULT_KEEP_DAYS })}
          />
          <span>Keep audio for {keepDays ?? DEFAULT_KEEP_DAYS} days after playing</span>
        </label>
        <label className="choice">
          <input
            type="radio"
            name="show-keep"
            checked={keepDays === null}
            onChange={() => update.mutate({ audio_keep_days: null })}
          />
          <span>Keep audio forever</span>
        </label>
        <p className="row-note wrap">
          {feed.source === 'folder'
            ? 'After that it plays from the folder.'
            : 'Keep forever if you want timestamps to stay exact.'}
        </p>
      </fieldset>
      <ShowNotifications feed={feed} />
      <div className="danger-zone">
        {confirming ? (
          <>
            <p>Unsubscribe from {feed.title ?? 'this show'} and delete its episodes?</p>
            <div className="show-actions">
              <button
                type="button"
                className="btn danger"
                disabled={unsubscribe.isPending}
                onClick={() => unsubscribe.mutate()}
              >
                Unsubscribe
              </button>
              <button type="button" className="btn quiet" onClick={() => setConfirming(false)}>
                Cancel
              </button>
            </div>
          </>
        ) : (
          <button type="button" className="btn danger" onClick={() => setConfirming(true)}>
            Unsubscribe
          </button>
        )}
      </div>
    </Sheet>
  )
}

/** How many "Speaker N is usually …" rows to offer: one past the last named, at least 3. */
const MIN_DEFAULT_ROWS = 3
const MAX_DEFAULT_ROWS = 12

/**
 * A show's default names (docs/ui.md §4.7): "Speaker 1 is usually …". Each is guessed for that
 * speaker on the show's episodes, where you haven't named them, and shown as a guess. Saved
 * when a field is left.
 */
function DefaultNames({ feed }: { feed: Feed }) {
  const client = useQueryClient()
  const id = useId()
  const [draft, setDraft] = useState<Record<string, string>>(feed.speaker_map)
  const save = useMutation({
    mutationFn: (map: Record<string, string>) => api.updateFeed(feed.id, { speaker_map: map }),
    onSettled: () =>
      Promise.all(
        [['feeds'], ['episodes'], ['speakers'], ['search']].map((queryKey) =>
          client.invalidateQueries({ queryKey }),
        ),
      ),
  })
  const last = Math.max(
    -1,
    ...Object.keys(draft)
      .filter((k) => draft[k]?.trim())
      .map((k) => Number(k.slice(1))),
  )
  const rows = Math.min(MAX_DEFAULT_ROWS, Math.max(MIN_DEFAULT_ROWS, last + 2))
  const commit = () => {
    const map = Object.fromEntries(
      Object.entries(draft)
        .map(([k, v]) => [k, v.trim()] as const)
        .filter(([, v]) => v !== ''),
    )
    const saved = feed.speaker_map
    const same =
      Object.keys(map).length === Object.keys(saved).length &&
      Object.entries(map).every(([k, v]) => saved[k] === v)
    if (!same) save.mutate(map)
  }

  return (
    <div className="default-names">
      <p className="row-note wrap">
        Default names, guessed on new and transcribed episodes until you rename someone:
      </p>
      {Array.from({ length: rows }, (_, k) => {
        const label = `S${k}`
        return (
          <label key={label} className="default-name" htmlFor={`${id}-${label}`}>
            <span>Speaker {k + 1} is usually</span>
            <input
              id={`${id}-${label}`}
              className="text-field"
              value={draft[label] ?? ''}
              placeholder="No default"
              maxLength={100}
              autoComplete="off"
              onChange={(e) => setDraft({ ...draft, [label]: e.target.value })}
              onBlur={commit}
              onKeyDown={(e) => {
                if (e.key === 'Enter') commit()
              }}
            />
          </label>
        )
      })}
      {save.isError && (
        <p className="form-error" role="alert">
          Couldn't save the names: {save.error.message}
        </p>
      )}
    </div>
  )
}
