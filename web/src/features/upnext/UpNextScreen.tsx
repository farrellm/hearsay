import '@/features/library/library.css'
import '@/features/player/player.css'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, type QueueItem } from '@/api/client'
import { queries } from '@/api/queries'
import { Artwork } from '@/components/Artwork'
import { formatClock, formatDuration } from '@/lib/format'

/** Up Next (docs/ui.md §4.5): the episodes to play, in order. */
export function UpNextScreen({ onOpenEpisode }: { onOpenEpisode: (id: number) => void }) {
  const queue = useQuery(queries.queue())
  const client = useQueryClient()
  const save = useMutation({
    mutationFn: (ids: number[]) => api.setQueue(ids),
    onMutate: (ids) => {
      // Reorder at once; the server's answer replaces it.
      const before = queue.data ?? []
      const byId = new Map(before.map((item) => [item.id, item]))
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

  if (queue.isPending) return <p className="loading">Loading</p>
  if (queue.isError) return <p className="form-error">{queue.error.message}</p>
  const items = queue.data
  if (items.length === 0)
    return (
      <section className="empty">
        <h2>Up Next is empty</h2>
        <p>Open an episode and choose Add to Up Next.</p>
      </section>
    )

  const ids = items.map((item) => item.id)
  const without = (id: number) => ids.filter((other) => other !== id)
  const moveUp = (index: number) => {
    const next = [...ids]
    const [id] = next.splice(index, 1)
    if (id !== undefined) next.splice(index - 1, 0, id)
    save.mutate(next)
  }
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
      <ol className="rows">
        {items.map((item, index) => (
          <li key={item.id} className={item.finished ? 'row queue-row played' : 'row queue-row'}>
            <button type="button" className="queue-open" onClick={() => onOpenEpisode(item.id)}>
              <Artwork sha={item.artwork} size={48} />
              <span className="row-text">
                <span className="row-title episode-title">{item.title ?? 'Untitled episode'}</span>
                <span className="row-note">{note(item)}</span>
              </span>
            </button>
            {index > 0 && (
              <button
                type="button"
                className="btn small quiet"
                aria-label={`Move ${item.title ?? 'episode'} up`}
                onClick={() => moveUp(index)}
              >
                ↑
              </button>
            )}
            <button
              type="button"
              className="btn small quiet"
              aria-label={`Remove ${item.title ?? 'episode'} from Up Next`}
              onClick={() => save.mutate(without(item.id))}
            >
              Remove
            </button>
          </li>
        ))}
      </ol>
    </>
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
