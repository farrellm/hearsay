import { useMutation, useQueryClient } from '@tanstack/react-query'

import { api } from '@/api/client'
import { queries } from '@/api/queries'
import { useToast } from '@/components/toast'

/** Add an episode to the end of Up Next (true), or take it out (false). */
export function useQueueChange(episodeId: number) {
  const client = useQueryClient()
  const toast = useToast()
  return useMutation({
    mutationFn: async (add: boolean) => {
      const queue = await client.query({ ...queries.queue(), staleTime: 0 })
      const ids = queue.map((q) => q.id).filter((id) => id !== episodeId)
      return api.setQueue(add ? [...ids, episodeId] : ids)
    },
    onSuccess: async (queue, add) => {
      client.setQueryData(queries.queue().queryKey, queue)
      toast(add ? 'Added to Up Next' : 'Removed from Up Next')
      await client.invalidateQueries(queries.episode(episodeId))
    },
  })
}

/** Mark an episode played (true) or unplayed (false). */
export function usePlayedChange(episode: { id: number; feedId: number; durationS: number | null }) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (played: boolean) =>
      api.savePlayback(episode.id, {
        position_s: played ? (episode.durationS ?? 0) : 0,
        finished: played,
      }),
    onSuccess: async () => {
      await Promise.all([
        client.invalidateQueries(queries.episode(episode.id)),
        client.invalidateQueries(queries.feeds()),
        client.invalidateQueries(queries.feed(episode.feedId)),
        client.invalidateQueries(queries.queue()),
      ])
    },
  })
}

/** Re-download: fetch the audio again, ahead of everything (design.md §7.3). */
export function useRedownload(episode: { id: number; feedId: number }) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api.redownload(episode.id),
    onSuccess: async () => {
      await Promise.all([
        client.invalidateQueries(queries.episode(episode.id)),
        client.invalidateQueries(queries.feed(episode.feedId)),
      ])
    },
  })
}

/** Transcribe now: queue the episode ahead of everything, and start a session for it. */
export function useTranscribeNow(episode: { id: number; feedId: number }) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api.process(episode.id, true),
    onSuccess: async () => {
      await Promise.all([
        client.invalidateQueries(queries.episode(episode.id)),
        client.invalidateQueries(queries.feed(episode.feedId)),
      ])
    },
  })
}
