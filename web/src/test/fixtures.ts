import type {
  EpisodeDetail,
  EpisodeSummary,
  FeedDetail,
  FeedSummary,
  QueueItem,
} from '@/api/client'

export const GRIDLOCK: FeedSummary = {
  id: 1,
  url: 'https://pods.example/gridlock.xml',
  title: 'Gridlock',
  author: 'Dana',
  artwork: 'a'.repeat(64),
  policy: 'auto',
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
    downloaded: true,
    chapters: [],
    default_speed: null,
    playback: null,
    in_queue: false,
    transcript: null,
    progress: null,
    session: null,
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
