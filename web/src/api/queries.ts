// Every server read the app makes, with its query key. Components use these rather than
// writing keys by hand, so invalidation always matches.

import { keepPreviousData, queryOptions } from '@tanstack/react-query'

import { api, type BookSort, type EntityKind, type SearchRequest } from './client'

export const queries = {
  health: () =>
    queryOptions({ queryKey: ['health'], queryFn: api.health, refetchInterval: 60_000 }),
  feeds: () => queryOptions({ queryKey: ['feeds'], queryFn: api.feeds }),
  // Live events (/api/events) say when these change; nothing polls.
  feed: (id: number) => queryOptions({ queryKey: ['feeds', id], queryFn: () => api.feed(id) }),
  episode: (id: number) =>
    queryOptions({ queryKey: ['episodes', id], queryFn: () => api.episode(id) }),
  /** The current transcript. It never changes (a new one is a new `version`), and it's keyed
   * apart from the episode, so refreshing the episode doesn't download it again. */
  transcript: (id: number, version: number) =>
    queryOptions({
      queryKey: ['transcripts', id, version],
      queryFn: () => api.transcript(id),
      staleTime: Infinity,
    }),
  /** The mentions found in an episode's transcript. Keyed under the episode, so the events
   * that refresh it (a scan finishing) refresh these too. */
  mentions: (id: number) =>
    queryOptions({ queryKey: ['episodes', id, 'mentions'], queryFn: () => api.mentions(id) }),
  queue: () => queryOptions({ queryKey: ['queue'], queryFn: api.queue }),
  /** The folder picker: the shared roots (null), or a folder inside one. */
  folders: (path: string | null) =>
    queryOptions({ queryKey: ['folders', path], queryFn: () => api.folders(path) }),
  /** The GPU chip and the Session sheet; `session` events replace it as it changes. */
  session: () => queryOptions({ queryKey: ['session'], queryFn: api.session }),
  settings: () => queryOptions({ queryKey: ['settings'], queryFn: api.settings }),
  /** The first `limit` episodes matching a search. While a new one loads, the last results
   * stay up, so typing doesn't flash the list away. */
  search: (search: SearchRequest, limit: number) =>
    queryOptions({
      queryKey: ['search', search, limit],
      queryFn: () => api.search(search, limit),
      enabled: search.q.trim() !== '',
      placeholderData: keepPreviousData,
    }),
  /** The names given to speakers, for the speaker filter. */
  speakers: () => queryOptions({ queryKey: ['speakers'], queryFn: api.speakers }),
  /** The Books tab (and Media, People) and a book's page, all under `entities`: what changes one (a lookup, a
   * scan, a pick) refreshes them all. */
  entities: (kind: EntityKind, sort: BookSort) =>
    queryOptions({
      queryKey: ['entities', 'list', kind, sort],
      queryFn: () => api.entities(kind, sort),
    }),
  book: (id: number) =>
    queryOptions({ queryKey: ['entities', 'book', id], queryFn: () => api.book(id) }),
  /** A film's or a person's page. */
  entity: (id: number) =>
    queryOptions({ queryKey: ['entities', 'entity', id], queryFn: () => api.entity(id) }),
  /** Open Library's works for what you typed into the book picker. */
  lookupBooks: (q: string) =>
    queryOptions({
      queryKey: ['lookup', q],
      queryFn: () => api.lookupBooks(q),
      enabled: q.trim() !== '',
      staleTime: Infinity,
    }),
}
