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
/** A pipeline stage (design.md §3); `extract:<kind>` scans the transcript for mentions. */
export type Stage =
  | 'download'
  | 'prepare'
  | 'transcribe'
  | 'index'
  | 'extract:book'
  | 'extract:media'
  | 'extract:person'
  | 'extract:link'
  | 'extract:ad_segment'
  | 'extract:summary'

/** Where a show's episodes come from: a feed, or a folder on the server (design.md §4.1). */
type Source = 'rss' | 'folder'
/** How a show lists its episodes: newest first, or by name, first to last. */
type EpisodeOrder = 'date' | 'name'

/** A show in the Library list. */
export interface FeedSummary {
  id: number
  url: string
  title: string | null
  author: string | null
  artwork: string | null
  policy: Policy
  source: Source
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
  /** Default names for its speakers, by label ("S0": "Dana"): guessed on its episodes. */
  speaker_map: Record<string, string>
  /** Announce its new transcripts on the devices with notifications on. */
  notify: boolean
  /** Days a played episode's audio is kept; null: forever (design.md §7.3). */
  audio_keep_days: number | null
  source: Source
  episode_order: EpisodeOrder
  error: string | null
  last_polled_at: string | null
}

/** A change to a show's settings. `speaker_map` is the whole map; a name of "" is none. */
export interface FeedChange {
  policy?: Policy
  diarize?: boolean
  notify?: boolean
  default_speed?: number
  speaker_map?: Record<string, string>
  /** null keeps audio forever. */
  audio_keep_days?: number | null
  episode_order?: EpisodeOrder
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

/** An ad or sponsor read (design.md §6.1): a band on the scrubber and in the transcript. */
export interface Ad {
  id: number
  start: number
  end: number
  sponsor: string | null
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
  /** While that task waits to be tried again: why its last run failed… */
  last_error: string | null
  /** …and when it runs again (null once that's past). */
  retry_at: string | null
  /** Stored on the server; otherwise it streams from the show's host (or plays from the
   * folder, for a folder show). */
  downloaded: boolean
  source: Source
  /** A folder show's episode that isn't stored, whose file has gone from the folder (or
   * changed since it was transcribed): it can't be played. */
  file_gone: boolean
  /** The feed's chapters; else, when it gives none, those found in the transcript. */
  chapters: Chapter[]
  /** The chapters were found in the transcript, not given by the feed. */
  chapters_generated: boolean
  /** A few sentences on the episode, from its transcript. */
  summary: string | null
  /** Its ads, in order. */
  ads: Ad[]
  default_speed: number | null
  playback: Playback | null
  in_queue: boolean
  transcript: TranscriptInfo | null
  /** A transcription in flight on the GPU. */
  progress: TranscribeProgress | null
  /** The transcription session, while one is up (or the last one's failure to start). */
  session: SessionSummary | null
  /** Seconds of audio the pipeline takes before this episode, while it waits. */
  ahead_s: number | null
}

/** The current transcript version (the words come from `/transcript`). */
interface TranscriptInfo {
  version: number
  language: string | null
  word_count: number | null
  created_at: string
  /** Seconds: the length of the audio it was transcribed from. */
  duration_s: number | null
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

/** A book mentioned in an episode (design.md §6.1). */
interface BookMention {
  id: number
  kind: 'book'
  /** Seconds: the start of the line it's quoted from. */
  t: number
  /** The words where it comes up, as transcribed. */
  quote: string
  data: {
    title: string
    author: string | null
    /** Who brought it up: a speaker of the transcript, by label ("S1")… */
    speaker: string | null
    /** …or a name the transcript gave. */
    recommended_by: string | null
    sentiment: 'recommends' | 'mentions' | 'criticizes'
  }
}

/** What a film, show or such is (design.md §6.1). */
export type MediaType = 'film' | 'show' | 'podcast' | 'article' | 'paper'

/** A film, show, podcast, article or paper mentioned in an episode. */
interface MediaMention {
  id: number
  kind: 'media'
  t: number
  quote: string
  data: {
    title: string
    type: MediaType
    creator: string | null
    /** Who brought it up: a speaker, by label, or a name the transcript gave. */
    speaker: string | null
    mentioned_by: string | null
  }
}

export type PersonRole = 'host' | 'guest' | 'mentioned'

/** A person named in an episode: a host, a guest, or someone talked about. */
interface PersonMention {
  id: number
  kind: 'person'
  t: number
  quote: string
  data: { name: string; role: PersonRole }
}

/** A web address or product listeners are pointed to ("go to example.com/show"). */
interface LinkMention {
  id: number
  kind: 'link'
  t: number
  quote: string
  /** At least one of `url` and `name`. */
  data: { url: string | null; name: string | null; code: string | null }
}

/** Something the LLM found in an episode (design.md §6). */
export type Mention = BookMention | MediaMention | PersonMention | LinkMention
export type MentionKind = Mention['kind']
/** The kinds the Books tab lists, each in its segment; links are on the episode screen only. */
export type EntityKind = Exclude<MentionKind, 'link'>

/** How far a book's lookup on Open Library got: not yet, found, or no good match. Films and
 * people have nothing to be looked up in: they're `named`. */
export type BookState = 'pending' | 'resolved' | 'unresolved' | 'named'
export type BookSort = 'recent' | 'mentions'

/** A book on Open Library, as a lookup offers it. */
export interface Work {
  /** Its key: "/works/OL123W". */
  ref: string
  title: string
  author: string | null
  year: number | null
  cover: number | null
}

/** A row of the Books tab (or of Media, or People). */
export interface BookSummary {
  id: number
  state: BookState
  /** A person's name. */
  title: string
  /** A film's creator. */
  author: string | null
  /** A film's type. */
  type: MediaType | null
  /** The cached cover. */
  image: string | null
  /** Episodes mentioning it (or crediting a person), and of those, how many recommend it (a
   * book), or have the person as a guest or a host. */
  episodes: number
  recommended: number
  guest: number
  host: number
  /** The newest of those episodes' publication. */
  last_at: string | null
}

/** A mention, as a book's page lists it. */
export interface BookMentionRow {
  id: number
  episode_id: number
  episode_title: string | null
  feed_title: string | null
  published_at: string | null
  artwork: string | null
  t: number
  quote: string
  data: BookMention['data']
  /** The speaker it's by, as the episode names them. */
  speaker: Speaker | null
}

/** A mention, as a film's or a person's page lists it. */
export type EntityMentionRow = Omit<BookMentionRow, 'data'> & {
  data: Exclude<Mention, BookMention | LinkMention>['data']
}

/** An episode a show's feed credits a person on (`podcast:person`). */
interface CreditRow {
  episode_id: number
  episode_title: string | null
  feed_title: string | null
  published_at: string | null
  artwork: string | null
  /** As the feed says it: "host", "guest", or another. */
  role: string | null
  /** Their page, if the feed gives one. */
  href: string | null
}

export interface BookDetail {
  id: number
  kind: 'book'
  state: BookState
  title: string
  author: string | null
  year: number | null
  image: string | null
  /** For an unresolved book: the works that came closest. */
  candidates: Work[]
  /** Its page on Open Library, once resolved. */
  url: string | null
  /** Newest episode first. */
  mentions: BookMentionRow[]
}

/** A film's or a person's page. */
export interface EntityDetail {
  id: number
  kind: Exclude<EntityKind, 'book'>
  state: BookState
  title: string
  author: string | null
  type: MediaType | null
  /** Newest episode first. */
  mentions: EntityMentionRow[]
  /** A person's episodes from the feeds, newest first. */
  credits: CreditRow[]
}

export interface TranscribeProgress {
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

/** A transcription session, as stored (design.md §7.2). */
interface SessionRow {
  id: number
  gpu: string
  state: 'starting' | 'ready' | 'stopping' | 'ended'
  started_at: string
  ready_at: string | null
  /** Compute units an hour, once measured. */
  unit_rate: number | null
  started_by: 'now' | 'manual' | 'backlog' | 'waited' | null
}

/** What the GPU chip and the Session sheet show (docs/ui.md §4.6). */
export interface SessionStatus {
  /** The live session; null when none is up. */
  session: SessionRow | null
  /** What starting or stopping is doing now. */
  step: string | null
  /** Why the last session failed to start. */
  error: string | null
  /** The episode being transcribed. */
  current:
    | (TranscribeProgress & { episode: number; title: string | null; feed_title: string | null })
    | null
  /** Episodes this session has transcribed. */
  done: number
  /** Episodes on their way to a transcript: downloading, preparing, or ready for the GPU. */
  waiting: { episodes: number; seconds: number; unknown: number }
  /** What the waiting audio will take, at the measured real-time factor. */
  estimate: {
    gpu: string
    real_time_factor: number
    /** Compute units an hour on that GPU. */
    rate: number
    gpu_seconds: number
    units: number
  }
  budget: {
    /** Units a month for automatic sessions; null: no cap. */
    cap: number | null
    spent: number
    balance: number | null
    min_balance: number
    checked_at: string | null
    /** The start of next month, when the cap resets. */
    resets_at: string
    over_cap: boolean
    below_reserve: boolean
  }
  /** Why automatic sessions aren't starting. */
  paused: 'budget' | 'reserve' | null
  rules: {
    min_batch_minutes: number
    /** When the longest wait will start a session, if nothing sooner does. */
    next_start: string | null
    /** Automatic sessions wait until then, after you stopped one. */
    held_until: string | null
    /** Transcribe now was asked for on the sheet, and is waiting for audio. */
    requested: boolean
  }
}

/** The settings the Session sheet changes (hearsay.toml's [scheduler] and [budget]). */
export interface SessionSettings {
  scheduler: {
    min_batch_minutes: number
    max_wait_hours: number
    idle_grace_minutes: number
    max_session_hours: number
    gpus: string[]
  }
  budget: { units_per_month: number | null; min_balance: number }
}

export type SettingsChange = {
  [K in keyof SessionSettings]?: Partial<SessionSettings[K]>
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
  /** In the order a backfill takes them: newest first, or a folder's by name. */
  durations: (number | null)[]
  /** A folder show's folder, as the server resolved it. */
  folder: string | null
}

/** A feed's link, or a folder on the server. */
export type Subscribe = ({ url: string } | { folder: string }) & {
  policy: Policy
  backfill_n: number
}

/** A folder in the folder picker. */
interface FolderEntry {
  name: string
  path: string
}

interface Subfolder extends FolderEntry {
  /** Audio files in it and its subfolders. */
  files: number
}

/** The folder picker's view of a folder; with no `path`, the shared roots. */
export interface FolderBrowse {
  path: string | null
  name: string | null
  /** The way down from its root, the root first. */
  parents: FolderEntry[]
  folders: Subfolder[]
  files: number
}

export interface Imported {
  added: number
  skipped: number
}

/** A run of a search snippet; `hit` runs are words the query matched. */
interface SnippetPart {
  text: string
  hit: boolean
}

/** A matching line of a transcript. */
export interface Moment {
  start: number
  end: number
  speaker: Speaker | null
  snippet: SnippetPart[]
}

export interface SearchEpisode {
  id: number
  feed_id: number
  feed_title: string | null
  title: string | null
  published_at: string | null
  duration_s: number | null
  artwork: string | null
  /** Its best matches, up to 3, in the order they're heard. */
  moments: Moment[]
}

export interface SearchResults {
  query: string
  /** best: by relevance; newest: every word is so common that the most recently transcribed
   * episodes come first. */
  order: 'best' | 'newest'
  episodes: SearchEpisode[]
  /** There are more episodes past these. */
  more: boolean
}

/** How a search finds moments (docs/design.md §8.1): by its words and meaning, fused; by its
 * words alone; or by meaning alone. */
export type SearchMode = 'both' | 'exact' | 'meaning'

/** What a search is narrowed to. Dates are `YYYY-MM-DD`, both days included; `speaker` is a
 * name given to a speaker. */
export interface SearchFilters {
  feed?: number | undefined
  from?: string | undefined
  to?: string | undefined
  speaker?: string | undefined
}

export interface SearchRequest {
  q: string
  mode: SearchMode
  filters: SearchFilters
}

function searchQuery({ q, mode, filters }: SearchRequest, limit: number): string {
  const params = new URLSearchParams({ q, mode, limit: String(limit) })
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined && value !== '') params.set(key, String(value))
  }
  return params.toString()
}

export const api = {
  health: () => request<Health>('GET', '/health'),
  feeds: () => request<FeedSummary[]>('GET', '/feeds'),
  feed: (id: number) => request<FeedDetail>('GET', `/feeds/${id}`),
  previewFeed: (url: string) => request<FeedPreview>('POST', '/feeds/preview', { url }),
  previewFolder: (folder: string) => request<FeedPreview>('POST', '/feeds/preview', { folder }),
  folders: (path: string | null) =>
    request<FolderBrowse>(
      'GET',
      path === null ? '/folders' : `/folders?${new URLSearchParams({ path }).toString()}`,
    ),
  subscribe: (body: Subscribe) => request<Feed>('POST', '/feeds', body),
  updateFeed: (id: number, body: FeedChange) => request<Feed>('PATCH', `/feeds/${id}`, body),
  unsubscribe: (id: number) => request<undefined>('DELETE', `/feeds/${id}`),
  refreshFeed: (id: number) => request<Feed>('POST', `/feeds/${id}/refresh`),
  importOpml: (file: Blob) =>
    request<Imported>('POST', '/feeds/import-opml', undefined, {
      body: file,
      type: 'text/x-opml',
    }),
  process: (episodeId: number, now = false) =>
    request<undefined>('POST', `/episodes/${episodeId}/process`, { now }),
  /** Download the audio again (it was deleted after playing, so it streams), right away. */
  redownload: (episodeId: number) => request<undefined>('POST', `/episodes/${episodeId}/download`),
  episode: (id: number) => request<EpisodeDetail>('GET', `/episodes/${id}`),
  transcript: (id: number) => request<Transcript>('GET', `/episodes/${id}/transcript`),
  mentions: (id: number) => request<Mention[]>('GET', `/episodes/${id}/items`),
  /** Name an episode's speakers, by label; null takes a name away. A name given here is
   * never a guess. Answers with the episode's speakers. */
  renameSpeakers: (id: number, names: Record<string, string | null>) =>
    request<Speaker[]>('PATCH', `/episodes/${id}/speakers`, { names }),
  savePlayback: (id: number, body: PlaybackUpdate) =>
    request<undefined>('PUT', `/playback/${id}`, body),
  session: () => request<SessionStatus>('GET', '/session'),
  startSession: (overBudget = false) =>
    request<undefined>('POST', '/session', { over_budget: overBudget }),
  stopSession: () => request<undefined>('DELETE', '/session'),
  settings: () => request<SessionSettings>('GET', '/settings'),
  saveSettings: (change: SettingsChange) => request<SessionSettings>('PUT', '/settings', change),
  queue: () => request<QueueItem[]>('GET', '/queue'),
  setQueue: (episodeIds: number[]) =>
    request<QueueItem[]>('PUT', '/queue', { episode_ids: episodeIds }),
  search: (search: SearchRequest, limit: number) =>
    request<SearchResults>('GET', `/search?${searchQuery(search, limit)}`),
  speakers: () => request<string[]>('GET', '/speakers'),
  entities: (kind: EntityKind, sort: BookSort) =>
    request<BookSummary[]>('GET', `/entities?kind=${kind}&sort=${sort}`),
  book: (id: number) => request<BookDetail>('GET', `/entities/${id}`),
  entity: (id: number) => request<EntityDetail>('GET', `/entities/${id}`),
  lookupBooks: (q: string) =>
    request<Work[]>('GET', `/entities/lookup?${new URLSearchParams({ kind: 'book', q })}`),
  /** This book is `work`; answers with the book it is now (another, after a merge). */
  pickBook: (id: number, work: Work) =>
    request<{ id: number }>('PATCH', `/entities/${id}`, { book: work }),
  /** Hide a mention or show it again, or link it to another book. */
  changeMention: (id: number, change: { hidden?: boolean; book?: Work }) =>
    request<{ id: number; entity_id: number | null; hidden: boolean }>(
      'PATCH',
      `/items/${id}`,
      change,
    ),
  pushKey: () => request<{ public_key: string }>('GET', '/push'),
  pushSubscribe: (sub: PushSubscriptionJSON) =>
    request<{ subscribed: boolean }>('POST', '/push/subscribe', sub),
  pushUnsubscribe: (endpoint: string) =>
    request<{ unsubscribed: boolean }>('POST', '/push/unsubscribe', { endpoint }),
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
