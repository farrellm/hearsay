// Every server read the app makes, with its query key. Components use these rather than
// writing keys by hand, so invalidation always matches.

import { queryOptions } from '@tanstack/react-query'

import { api } from './client'

export const queries = {
  health: () =>
    queryOptions({ queryKey: ['health'], queryFn: api.health, refetchInterval: 60_000 }),
  feeds: () => queryOptions({ queryKey: ['feeds'], queryFn: api.feeds }),
  feed: (id: number) =>
    queryOptions({
      queryKey: ['feeds', id],
      queryFn: () => api.feed(id),
      // Until live events arrive (M2.4), follow downloads by asking again while any are going.
      refetchInterval: (query) =>
        query.state.data?.episodes.some((e) => e.task === 'pending' || e.task === 'running')
          ? 5_000
          : false,
    }),
  episode: (id: number) =>
    queryOptions({
      queryKey: ['episodes', id],
      queryFn: () => api.episode(id),
      // Until live events arrive (M2.4), follow its way through the pipeline by asking again
      // while something is moving: a stage running, or Transcribe now on its way.
      refetchInterval: (query) => {
        const e = query.state.data
        if (!e) return false
        return e.task === 'running' || (e.task === 'pending' && e.now) || e.progress !== null
          ? 3_000
          : false
      },
    }),
  /** The current transcript. It never changes (a new one is a new `version`), and it's keyed
   * apart from the episode, so refreshing the episode doesn't download it again. */
  transcript: (id: number, version: number) =>
    queryOptions({
      queryKey: ['transcripts', id, version],
      queryFn: () => api.transcript(id),
      staleTime: Infinity,
    }),
  queue: () => queryOptions({ queryKey: ['queue'], queryFn: api.queue }),
}
