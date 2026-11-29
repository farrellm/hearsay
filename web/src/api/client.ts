// Typed client for the Hearsay server API (/api, design.md §10).

class ApiError extends Error {
  override readonly name = 'ApiError'
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function request<T>(
  method: string,
  route: string,
  body?: unknown,
  raw?: { body: BodyInit; type: string },
): Promise<T> {
  const init: RequestInit = { method }
  if (raw) {
    init.headers = { 'Content-Type': raw.type }
    init.body = raw.body
  } else if (body !== undefined) {
    init.headers = { 'Content-Type': 'application/json' }
    init.body = JSON.stringify(body)
  }
  const res = await fetch(`/api${route}`, init)
  if (!res.ok) {
    let message = `HTTP ${res.status}`
    try {
      const data = (await res.json()) as { detail?: unknown }
      if (typeof data.detail === 'string') message = data.detail
    } catch {
      // Not JSON (a proxy's error page): keep the status line.
    }
    throw new ApiError(res.status, message)
  }
  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

export interface Health {
  status: 'ok'
  version: string
  schema: number
}

export type Policy = 'auto' | 'manual'
type TaskStatus = 'pending' | 'running' | 'done' | 'error'
/** A pipeline stage (design.md §3); later phases add index and extract. */
export type Stage = 'download' | 'prepare' | 'transcribe'

/** A show in the Library list. */
export interface FeedSummary {
  id: number
  url: string
  title: string | null
  author: string | null
  artwork: string | null
  policy: Policy
  error: string | null
  episode_count: number
  unplayed: number
  newest_title: string | null
  newest_published_at: string | null
}

export interface Feed {
  id: number
  url: string
  title: string | null
  author: string | null
  description: string | null
  link: string | null
  artwork: string | null
  policy: Policy
  backfill_n: number
  diarize: boolean
  error: string | null
  last_polled_at: string | null
}

export interface EpisodeSummary {
  id: number
  title: string | null
  published_at: string | null
  duration_s: number | null
  state: string
  /** Why its latest stage failed, e.g. "Download failed: …". */
  error: string | null
  artwork: string | null
  /** The stage of its latest task: where it is in the pipeline. */
  stage: Stage | null
  /** That task's status; null if nothing was ever queued. */
  task: TaskStatus | null
  finished: boolean
}

export interface FeedDetail {
  feed: Feed
  episodes: EpisodeSummary[]
}

export interface Chapter {
  start: number
  title: string
}

interface Playback {
  position_s: number
  /** null: the show's default speed. */
  speed: number | null
  finished: boolean
  updated_at: string
}

/** An episode as the episode screen and the player show it. */
export interface EpisodeDetail {
  id: number
  feed_id: number
  feed_title: string | null
  title: string | null
  /** Show notes: HTML, sanitized by the server. */
  description: string | null
  link: string | null
  published_at: string | null
  duration_s: number | null
  artwork: string | null
  state: string
  error: string | null
  /** The stage of its latest task: where it is in the pipeline. */
  stage: Stage | null
  /** That task's status; null if nothing was ever queued. */
  task: TaskStatus | null
  /** That task is queued for Transcribe now. */
  now: boolean
  /** Stored on the server; otherwise it streams from the show's host. */
  downloaded: boolean
  chapters: Chapter[]
  default_speed: number | null
  playback: Playback | null
  in_queue: boolean
  transcript: TranscriptInfo | null
  /** A transcription in flight on the GPU. */
  progress: TranscribeProgress | null
  /** The transcription session, while one is up (or the last one's failure to start). */
  session: SessionSummary | null
}

/** The current transcript version (the words come from `/transcript`). */
interface TranscriptInfo {
  version: number
  language: string | null
  word_count: number | null
  created_at: string
  speakers: Speaker[]
}

/** A transcript's speaker: its label from diarization, and a name if it has one. */
export interface Speaker {
  /** "S0", "S1", … */
  label: string
  name: string | null
  /** The name is the show's default, not confirmed (docs/ui.md principle 5). */
  guessed: boolean
}

/** A transcript as the worker wrote it (design.md §5.1). Times are seconds. */
export interface Transcript {
  language: string
  duration_s: number
  speakers: string[]
  segments: Segment[]
}

interface Segment {
  i: number
  start: number
  end: number
  /** Absent when the show isn't diarized. */
  speaker?: string | null
  text: string
  /** Word timings; empty for a transcript without them. Each `w` is stripped of spaces. */
  words?: { w: string; s: number; e: number; p?: number }[]
}

interface TranscribeProgress {
  status: 'uploading' | 'queued' | 'running'
  stage: 'decode' | 'asr' | 'align' | 'diarize' | 'assemble' | null
  /** 0–1, of the job's GPU work. */
  progress: number
}

interface SessionSummary {
  state: 'starting' | 'ready' | 'stopping' | 'ended'
  /** What starting is doing: "Allocating a T4", "Installing the worker", … */
  step: string | null
  gpu: string | null
  error: string | null
}

/** An episode in Up Next. */
export interface QueueItem {
  id: number
  feed_id: number
  feed_title: string | null
  title: string | null
  published_at: string | null
  duration_s: number | null
  artwork: string | null
  position_s: number
  finished: boolean
}

export interface PlaybackUpdate {
  position_s: number
  speed?: number
  finished?: boolean
}

export interface FeedPreview {
  url: string
  title: string
  author: string | null
  image: string | null
  feed_id: number | null
  durations: (number | null)[]
}

export interface Subscribe {
  url: string
  policy: Policy
  backfill_n: number
}

export interface Imported {
  added: number
  skipped: number
}

export const api = {
  health: () => request<Health>('GET', '/health'),
  feeds: () => request<FeedSummary[]>('GET', '/feeds'),
  feed: (id: number) => request<FeedDetail>('GET', `/feeds/${id}`),
  previewFeed: (url: string) => request<FeedPreview>('POST', '/feeds/preview', { url }),
  subscribe: (body: Subscribe) => request<Feed>('POST', '/feeds', body),
  updateFeed: (id: number, body: { policy?: Policy; diarize?: boolean; default_speed?: number }) =>
    request<Feed>('PATCH', `/feeds/${id}`, body),
  unsubscribe: (id: number) => request<undefined>('DELETE', `/feeds/${id}`),
  refreshFeed: (id: number) => request<Feed>('POST', `/feeds/${id}/refresh`),
  importOpml: (file: Blob) =>
    request<Imported>('POST', '/feeds/import-opml', undefined, {
      body: file,
      type: 'text/x-opml',
    }),
  process: (episodeId: number, now = false) =>
    request<undefined>('POST', `/episodes/${episodeId}/process`, { now }),
  episode: (id: number) => request<EpisodeDetail>('GET', `/episodes/${id}`),
  transcript: (id: number) => request<Transcript>('GET', `/episodes/${id}/transcript`),
  savePlayback: (id: number, body: PlaybackUpdate) =>
    request<undefined>('PUT', `/playback/${id}`, body),
  queue: () => request<QueueItem[]>('GET', '/queue'),
  setQueue: (episodeIds: number[]) =>
    request<QueueItem[]>('PUT', '/queue', { episode_ids: episodeIds }),
}

/** Save the place as the page goes away: a beacon outlives the page, where fetch may not. */
export function beaconPlayback(id: number, body: PlaybackUpdate): void {
  const data = new Blob([JSON.stringify(body)], { type: 'application/json' })
  if (!navigator.sendBeacon(`/api/playback/${id}`, data)) void api.savePlayback(id, body)
}

/** An episode's audio: the stored file with Range, or a redirect to the show's host. */
export function audioUrl(id: number): string {
  return `/api/audio/${id}`
}

export const OPML_EXPORT_URL = '/api/feeds/export-opml'

/** A cached artwork file (`size` px on its longer side). */
export function imageUrl(sha: string, size: 128 | 512): string {
  return `/api/images/${sha}-${size}.webp`
}
