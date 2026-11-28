import '@/features/library/library.css'
import '@/features/player/player.css'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, type QueueItem } from '@/api/client'
import { queries } from '@/api/queries'
import { Artwork } from '@/components/Artwork'
import { SwipeRow } from '@/components/SwipeRow'
import { formatClock, formatDuration } from '@/lib/format'

import { useReorder } from './useReorder'

/** Up Next (docs/ui.md §4.5): the episodes to play, in order. */
export function UpNextScreen({ onOpenEpisode }: { onOpenEpisode: (id: number) => void }) {
  const queue = useQuery(queries.queue())
  const client = useQueryClient()
  const save = useMutation({
    mutationFn: (ids: number[]) => api.setQueue(ids),
    onMutate: (ids) => {
      // Change the list at once; the server's answer replaces it.
      const byId = new Map((queue.data ?? []).map((item) => [item.id, item]))
      client.setQueryData(
        queries.queue().queryKey,
        ids.flatMap((id) => byId.get(id) ?? []),
      )
    },
    onSuccess: (items) => client.setQueryData(queries.queue().queryKey, items),
    onError: () => client.invalidateQueries(queries.queue()),
    onSettled: (_items, _error, ids) =>
      Promise.all(ids.map((id) => client.invalidateQueries(queries.episode(id)))),
  })
  const items = queue.data ?? []
  const ids = items.map((item) => item.id)
  const { listRef, handle, rowStyle, moving, lifted } = useReorder(ids, (next) => save.mutate(next))

  if (queue.isPending) return <p className="loading">Loading</p>
  if (queue.isError) return <p className="form-error">{queue.error.message}</p>
  if (items.length === 0)
    return (
      <section className="empty">
        <h2>Up Next is empty</h2>
        <p>Swipe left on any episode to add it here.</p>
      </section>
    )

  const anyPlayed = items.some((item) => item.finished)

  return (
    <>
      {anyPlayed && (
        <div className="show-actions">
          <button
            type="button"
            className="btn quiet"
            onClick={() => save.mutate(items.filter((i) => !i.finished).map((i) => i.id))}
          >
            Clear played
          </button>
        </div>
      )}
      <ol ref={listRef} className={moving ? 'rows queue moving' : 'rows queue'}>
        {items.map((item, index) => {
          const title = item.title ?? 'Untitled episode'
          return (
            <SwipeRow
              key={item.id}
              className={['row queue-row', item.finished && 'played', lifted === index && 'lifted']
                .filter(Boolean)
                .join(' ')}
              style={rowStyle(index)}
              left={{
                label: 'Remove',
                run: () => save.mutate(ids.filter((id) => id !== item.id)),
              }}
            >
              <button type="button" className="queue-open" onClick={() => onOpenEpisode(item.id)}>
                <Artwork sha={item.artwork} size={48} />
                <span className="row-text">
                  <span className="row-title episode-title">{title}</span>
                  <span className="row-note">{note(item)}</span>
                </span>
              </button>
              <button
                type="button"
                className="drag-handle"
                aria-label={`Reorder ${title}`}
                aria-keyshortcuts="ArrowUp ArrowDown"
                title="Drag to reorder"
                {...handle(index)}
              >
                <HandleIcon />
              </button>
            </SwipeRow>
          )
        })}
      </ol>
    </>
  )
}

function HandleIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden>
      <path
        d="M5 8h14M5 12h14M5 16h14"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
      />
    </svg>
  )
}

function note(item: QueueItem): string {
  const parts = [item.feed_title]
  if (item.finished) parts.push('Played')
  else if (item.duration_s !== null && item.position_s >= 1)
    parts.push(`${formatClock(item.duration_s - item.position_s)} left`)
  else if (item.duration_s !== null) parts.push(formatDuration(item.duration_s))
  return parts.filter(Boolean).join(', ')
}
