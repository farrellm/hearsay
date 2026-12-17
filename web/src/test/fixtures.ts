import type {
  EpisodeDetail,
  EpisodeSummary,
  FeedDetail,
  FeedSummary,
  QueueItem,
  SessionStatus,
  Transcript,
} from '@/api/client'

export const GRIDLOCK: FeedSummary = {
  id: 1,
  url: 'https://pods.example/gridlock.xml',
  title: 'Gridlock',
  author: 'Dana',
  artwork: 'a'.repeat(64),
  policy: 'auto',
  source: 'rss',
  error: null,
  episode_count: 3,
  unplayed: 2,
  newest_title: 'The battery problem nobody budgets for',
  newest_published_at: '2026-10-28T14:00:00+00:00',
}

/** An episode in a show's list. */
export function episodeSummary(id: number, changes: Partial<EpisodeSummary> = {}): EpisodeSummary {
  return {
    id,
    title: `Episode ${id}`,
    published_at: '2026-10-28T14:00:00+00:00',
    duration_s: 4320,
    state: 'discovered',
    error: null,
    artwork: null,
    stage: null,
    task: null,
    finished: false,
    ...changes,
  }
}

export function gridlockDetail(changes: Partial<FeedDetail['feed']> = {}): FeedDetail {
  return {
    feed: {
      id: 1,
      url: GRIDLOCK.url,
      title: 'Gridlock',
      author: 'Dana',
      description: null,
      link: null,
      artwork: GRIDLOCK.artwork,
      policy: 'auto',
      backfill_n: 10,
      diarize: true,
      speaker_map: {},
      notify: false,
      audio_keep_days: 30,
      source: 'rss',
      episode_order: 'date',
      error: null,
      last_polled_at: '2026-11-01T10:00:00+00:00',
      ...changes,
    },
    episodes: [
      episodeSummary(3, {
        title: 'The battery problem nobody budgets for',
        stage: 'download',
        task: 'pending',
      }),
      episodeSummary(2, { state: 'downloaded', finished: true }),
      episodeSummary(1),
    ],
  }
}

export function episodeDetail(id: number, changes: Partial<EpisodeDetail> = {}): EpisodeDetail {
  return {
    id,
    feed_id: 1,
    feed_title: 'Gridlock',
    title: `Episode ${id}`,
    description: '<p>Dana and Marcus on <b>storage</b>.</p><p>Links below.</p>',
    link: null,
    published_at: '2026-10-28T14:00:00+00:00',
    duration_s: 4320,
    artwork: null,
    state: 'downloaded',
    error: null,
    stage: 'download',
    task: 'done',
    now: false,
    last_error: null,
    retry_at: null,
    downloaded: true,
    source: 'rss',
    file_gone: false,
    chapters: [],
    chapters_generated: false,
    summary: null,
    ads: [],
    default_speed: null,
    playback: null,
    in_queue: false,
    transcript: null,
    progress: null,
    session: null,
    ahead_s: null,
    ...changes,
  }
}

export function queueItem(id: number, changes: Partial<QueueItem> = {}): QueueItem {
  return {
    id,
    feed_id: 1,
    feed_title: 'Gridlock',
    title: `Episode ${id}`,
    published_at: '2026-10-28T14:00:00+00:00',
    duration_s: 4320,
    artwork: null,
    position_s: 0,
    finished: false,
    ...changes,
  }
}

/** Episode `id`, transcribed: Dana and Marcus (a guess) on storage. */
export function transcribedDetail(id: number, changes: Partial<EpisodeDetail> = {}): EpisodeDetail {
  return episodeDetail(id, {
    state: 'transcribed',
    stage: 'transcribe',
    task: 'done',
    transcript: {
      version: 1,
      language: 'en',
      word_count: 30,
      created_at: '2026-11-29T10:00:00+00:00',
      duration_s: 4320,
      speakers: [
        { label: 'S0', name: 'Dana', guessed: false },
        { label: 'S1', name: 'Marcus', guessed: true },
      ],
    },
    ...changes,
  })
}

/** Word timings for `text`, spoken from `start`, `step` seconds a word. */
function timed(text: string, start: number, step = 0.4) {
  return text.split(' ').map((w, k) => ({
    w,
    s: start + k * step,
    e: start + k * step + step * 0.75,
    p: 0.98,
  }))
}

const LINES: [number, string, string][] = [
  [2.0, 'S0', 'So the question is whether the grid can take it.'],
  [9.0, 'S1', "It can't, not without storage."],
  [12.5, 'S1', "That's the part nobody budgets for."],
  [65.0, 'S0', 'Right, and the storage gets cheaper every year.'],
]

export const TRANSCRIPT: Transcript = {
  language: 'en',
  duration_s: 4320,
  speakers: ['S0', 'S1'],
  segments: LINES.map(([start, speaker, text], i) => {
    const words = timed(text, start)
    return { i, start, end: (words.at(-1)?.e ?? start) + 0.1, speaker, text, words }
  }),
}

/** The Session status with nothing running and nothing waiting. */
export const IDLE_SESSION: SessionStatus = {
  session: null,
  step: null,
  error: null,
  current: null,
  done: 0,
  waiting: { episodes: 0, seconds: 0, unknown: 0 },
  estimate: { gpu: 'T4', real_time_factor: 12, rate: 1.8, gpu_seconds: 0, units: 0 },
  budget: {
    cap: 50,
    spent: 14,
    balance: 86,
    min_balance: 10,
    checked_at: '2026-11-29T12:00:00+00:00',
    resets_at: '2026-12-01T00:00:00-05:00',
    over_cap: false,
    below_reserve: false,
  },
  paused: null,
  rules: { min_batch_minutes: 120, next_start: null, held_until: null, requested: false },
}

/** A session status, from idle. */
export function sessionStatus(changes: Partial<SessionStatus> = {}): SessionStatus {
  return { ...IDLE_SESSION, ...changes }
}
