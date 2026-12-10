import { type QueryClient, useQueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'

import type { SessionStatus, TranscribeProgress } from '@/api/client'
import { queries } from '@/api/queries'

type ServerEvent =
  | { type: 'hello' }
  | ({ type: 'session' } & SessionStatus)
  | ({ type: 'progress'; episode: number } & TranscribeProgress)
  | { type: 'episode'; id: number; feed: number }
  | { type: 'feeds' }
  | { type: 'books' }

function parse(data: string): ServerEvent | null {
  try {
    const event = JSON.parse(data) as unknown
    if (typeof event !== 'object' || event === null || !('type' in event)) return null
    const e = event as Record<string, unknown>
    switch (e.type) {
      case 'hello':
      case 'feeds':
      case 'books':
        return event as ServerEvent
      case 'session':
        return 'waiting' in e && 'budget' in e ? (event as ServerEvent) : null
      case 'progress':
        return typeof e.episode === 'number' ? (event as ServerEvent) : null
      case 'episode':
        return typeof e.id === 'number' && typeof e.feed === 'number'
          ? (event as ServerEvent)
          : null
      default:
        return null
    }
  } catch {
    return null
  }
}

/** Apply one event from `/api/events` to the query cache. */
function applyEvent(qc: QueryClient, data: string): void {
  const event = parse(data)
  if (event === null) {
    // Not an event this app can read (a newer server): fetch everything instead.
    void qc.invalidateQueries()
    return
  }
  switch (event.type) {
    case 'hello':
      // (Re)connected: anything may have changed while we were away.
      void qc.invalidateQueries()
      break
    case 'session': {
      const { type: _type, ...status } = event
      qc.setQueryData(queries.session().queryKey, status)
      break
    }
    case 'progress': {
      const { type: _type, episode, ...progress } = event
      qc.setQueryData(queries.episode(episode).queryKey, (e) => e && { ...e, progress })
      break
    }
    case 'episode':
      void qc.invalidateQueries({ queryKey: queries.episode(event.id).queryKey })
      void qc.invalidateQueries({ queryKey: queries.feed(event.feed).queryKey })
      void qc.invalidateQueries({ queryKey: queries.feeds().queryKey, exact: true })
      // A scan may have found books.
      void qc.invalidateQueries({ queryKey: ['entities'] })
      break
    case 'books':
      // A book was looked up on Open Library.
      void qc.invalidateQueries({ queryKey: ['entities'] })
      break
    case 'feeds':
      void qc.invalidateQueries({ queryKey: queries.feeds().queryKey })
      break
  }
}

/** Follow `/api/events` and keep the query cache in step with the server. */
export function useServerEvents() {
  const qc = useQueryClient()

  useEffect(() => {
    const source = new EventSource('/api/events')
    const onMessage = (msg: MessageEvent<string>) => applyEvent(qc, msg.data)
    source.addEventListener('message', onMessage)

    // iOS suspends the app in the background, and the stream with it; fetch again on return.
    const onVisible = () => {
      if (document.visibilityState === 'visible') void qc.invalidateQueries()
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      source.close()
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [qc])
}
