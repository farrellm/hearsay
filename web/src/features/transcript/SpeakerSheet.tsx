import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useId, useState } from 'react'

import { api, type EpisodeDetail, type Speaker } from '@/api/client'
import { queries } from '@/api/queries'
import { Sheet } from '@/components/Sheet'
import { useToast } from '@/components/toast'

import { speakerName } from './model'

/**
 * Rename a speaker (docs/ui.md §4.1): the name holds for this episode, and isn't a guess any
 * more. Optionally it also becomes the show's default for that speaker, guessed on its other
 * episodes where nobody has a name of yours.
 */
export function SpeakerSheet({
  episode,
  label,
  speakers,
  onClose,
}: {
  episode: EpisodeDetail
  label: string
  speakers: Speaker[]
  onClose: () => void
}) {
  const client = useQueryClient()
  const toast = useToast()
  const id = useId()
  const known = speakers.find((s) => s.label === label)
  const shown = speakerName(label, speakers)
  const generic = speakerName(label, []).name
  const show = episode.feed_title ?? 'this show'
  const feed = useQuery(queries.feed(episode.feed_id))
  const defaults = feed.data?.feed.speaker_map ?? {}
  const [name, setName] = useState(known?.name ?? '')
  const [forShow, setForShow] = useState(false)

  const save = useMutation({
    mutationFn: async (to: string | null) => {
      await api.renameSpeakers(episode.id, { [label]: to })
      if (forShow) {
        const map = Object.fromEntries(Object.entries(defaults).filter(([k]) => k !== label))
        await api.updateFeed(episode.feed_id, { speaker_map: to ? { ...map, [label]: to } : map })
      }
    },
    onSuccess: (_, to) => {
      toast(to ? `Renamed to ${to}` : 'Name removed')
      onClose()
    },
    onSettled: () =>
      Promise.all(
        [['episodes'], ['feeds'], ['speakers'], ['search'], ['entities']].map((queryKey) =>
          client.invalidateQueries({ queryKey }),
        ),
      ),
  })

  return (
    <Sheet title={`Rename ${shown.name}${shown.guessed ? '?' : ''}`} onClose={onClose}>
      <form
        className="speaker-form"
        onSubmit={(e) => {
          e.preventDefault()
          save.mutate(name.trim() || null)
        }}
      >
        {known?.name && known.guessed && (
          <div className="speaker-guess">
            <p className="row-note wrap">
              A guess: {show} usually calls {generic} {known.name}.
            </p>
            <button
              type="button"
              className="btn"
              disabled={save.isPending}
              onClick={() => save.mutate(known.name)}
            >
              Yes, that's {known.name}
            </button>
          </div>
        )}
        <label className="field" htmlFor={id}>
          Name
        </label>
        <input
          id={id}
          className="text-field"
          value={name}
          placeholder={generic}
          maxLength={100}
          autoComplete="off"
          onChange={(e) => setName(e.target.value)}
        />
        <label className="choice">
          <input
            type="checkbox"
            checked={forShow}
            disabled={!feed.isSuccess}
            onChange={(e) => setForShow(e.target.checked)}
          />
          <span>
            Guess this for {generic} in other episodes of {show}
          </span>
        </label>
        {save.isError && (
          <p className="form-error" role="alert">
            Couldn't rename: {save.error.message}
          </p>
        )}
        <div className="sheet-actions">
          <button type="submit" className="btn primary" disabled={save.isPending}>
            Save
          </button>
          {known?.name && (
            <button
              type="button"
              className="btn quiet"
              disabled={save.isPending}
              onClick={() => save.mutate(null)}
            >
              Remove name
            </button>
          )}
        </div>
      </form>
    </Sheet>
  )
}
