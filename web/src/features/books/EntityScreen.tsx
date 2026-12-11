import './books.css'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { api, type EntityDetail, type EntityMentionRow } from '@/api/client'
import { queries } from '@/api/queries'
import { Sheet } from '@/components/Sheet'
import { useToast } from '@/components/toast'
import { formatClock } from '@/lib/format'

import { creditRole, mediaNote, ROLE, whoMentioned } from './mention'
import { CreditRow, MentionRow } from './MentionRow'

/**
 * A film's or a person's page (docs/ui.md §4.4): what it is, and each mention, newest episode
 * first, opening its moment. A person's page also lists the episodes their shows' feeds credit
 * them on. Each mention's ⋯ hides it. There's nothing to look these up in, so there's no
 * picking which one it is.
 */
export function EntityScreen({
  id,
  onOpenMoment,
}: {
  id: number
  onOpenMoment: (episodeId: number, t?: number) => void
}) {
  const entity = useQuery(queries.entity(id))
  const client = useQueryClient()
  const toast = useToast()
  const [actions, setActions] = useState<EntityMentionRow | null>(null)

  const hide = useMutation({
    mutationFn: ({ mention, hidden }: { mention: EntityMentionRow; hidden: boolean }) =>
      api.changeMention(mention.id, { hidden }),
    onSuccess: (_, { mention, hidden }) => {
      void client.invalidateQueries({ queryKey: ['entities'] })
      void client.invalidateQueries({ queryKey: queries.mentions(mention.episode_id).queryKey })
      if (hidden)
        toast('Hidden', { label: 'Undo', run: () => hide.mutate({ mention, hidden: false }) })
    },
    onError: (e: Error) => toast(`Couldn't change it: ${e.message}`),
  })

  if (entity.isPending) return <p className="loading">Loading</p>
  if (entity.isError)
    return (
      <p className="hint alert" role="alert">
        {entity.error.message === 'Unknown book'
          ? "This isn't in the library anymore."
          : `Couldn't load it: ${entity.error.message}`}
      </p>
    )
  const e = entity.data
  const note = e.kind === 'media' ? mediaNote(e.type, e.author) : null

  return (
    <section className="book">
      <div className="book-facts">
        <h2>{e.title}</h2>
        {note && <p className="row-note wrap">{note}</p>}
      </div>
      {e.mentions.length === 0 && e.credits.length === 0 ? (
        <p className="hint">No mentions are shown. The ones you hid are left out.</p>
      ) : (
        e.mentions.length > 0 && (
          <ol className="rows book-mentions" aria-label="Mentions">
            {e.mentions.map((m) => (
              <li key={m.id} className="book-mention">
                <MentionRow
                  mention={m}
                  who={who(m)}
                  onOpen={() => onOpenMoment(m.episode_id, m.t)}
                />
                <button
                  type="button"
                  className="mention-more"
                  aria-label={`More for the mention at ${formatClock(m.t)}`}
                  onClick={() => setActions(m)}
                >
                  ⋯
                </button>
              </li>
            ))}
          </ol>
        )
      )}
      <Credits entity={e} onOpen={(episodeId) => onOpenMoment(episodeId)} />
      {actions && (
        <Sheet title={actions.episode_title ?? 'Untitled episode'} onClose={() => setActions(null)}>
          <blockquote className="segment-quote">{actions.quote}</blockquote>
          <div className="sheet-actions">
            <button
              type="button"
              className="btn"
              onClick={() => {
                setActions(null)
                hide.mutate({ mention: actions, hidden: true })
              }}
            >
              Not a mention of {e.title}
            </button>
          </div>
        </Sheet>
      )}
    </section>
  )
}

/** Who brought a film up, or how a person comes up in the mention. */
function who(m: EntityMentionRow): string {
  if ('role' in m.data) return ROLE[m.data.role]
  return whoMentioned(m.data, m.speaker ? [m.speaker] : [])
}

/** The episodes a person's shows credit them on, in their feeds. */
function Credits({ entity, onOpen }: { entity: EntityDetail; onOpen: (id: number) => void }) {
  if (entity.credits.length === 0) return null
  return (
    <section className="credits" aria-labelledby="credits-heading">
      <h3 id="credits-heading">Credited by the show</h3>
      <ol className="rows book-mentions" aria-label="Credits">
        {entity.credits.map((c) => (
          <li key={c.episode_id} className="book-mention">
            <CreditRow episode={c} role={creditRole(c.role)} onOpen={() => onOpen(c.episode_id)} />
          </li>
        ))}
      </ol>
    </section>
  )
}
