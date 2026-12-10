import './books.css'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { api, type BookDetail, type BookMentionRow, type Work } from '@/api/client'
import { queries } from '@/api/queries'
import { Artwork } from '@/components/Artwork'
import { Sheet } from '@/components/Sheet'
import { useToast } from '@/components/toast'
import { formatClock, formatDate } from '@/lib/format'

import { BookCover } from './BookCover'
import { BookPicker, WorkList } from './BookPicker'
import { howMentioned, shortTitle } from './mention'

/** What the picker is choosing a book for: this book (every mention of it), or one mention. */
type Picking = { for: 'book' } | { for: 'mention'; mention: BookMentionRow }

/**
 * A book's page (docs/ui.md §4.4): its cover, title and author, its Open Library link, and
 * each mention, newest episode first, opening its moment. An unresolved book leads with
 * "Which book is this?". Each mention's ⋯ hides it or moves it to another book.
 */
export function BookScreen({
  id,
  onOpenBook,
  onOpenMoment,
}: {
  id: number
  /** Show another book in this one's place (this one was merged into it). */
  onOpenBook: (id: number) => void
  onOpenMoment: (episodeId: number, t: number) => void
}) {
  const book = useQuery(queries.book(id))
  const client = useQueryClient()
  const toast = useToast()
  const [picking, setPicking] = useState<Picking | null>(null)
  const [actions, setActions] = useState<BookMentionRow | null>(null)

  const refresh = (episodeId?: number) => {
    void client.invalidateQueries({ queryKey: ['entities'] })
    if (episodeId !== undefined)
      void client.invalidateQueries({ queryKey: queries.mentions(episodeId).queryKey })
  }
  const failed = (e: Error) => toast(`Couldn't change it: ${e.message}`)

  const pick = useMutation({
    mutationFn: (work: Work) => api.pickBook(id, work),
    onSuccess: ({ id: into }, work) => {
      refresh()
      toast(`Linked to ${shortTitle(work.title)}`)
      if (into !== id) onOpenBook(into)
    },
    onError: failed,
  })
  const change = useMutation({
    mutationFn: ({
      mention,
      ...body
    }: {
      mention: BookMentionRow
      hidden?: boolean
      book?: Work
    }) => api.changeMention(mention.id, body),
    onSuccess: (_, { mention, hidden, book: work }) => {
      refresh(mention.episode_id)
      if (work) toast(`Moved to ${shortTitle(work.title)}`)
      else if (hidden)
        toast('Hidden', {
          label: 'Undo',
          run: () => change.mutate({ mention, hidden: false }),
        })
    },
    onError: failed,
  })

  if (book.isPending) return <p className="loading">Loading</p>
  if (book.isError)
    return (
      <p className="hint alert" role="alert">
        {book.error.message === 'Unknown book'
          ? "This book isn't in the library anymore."
          : `Couldn't load the book: ${book.error.message}`}
      </p>
    )
  const b = book.data

  const onPick = (work: Work) => {
    const target = picking
    setPicking(null)
    if (target?.for === 'mention') change.mutate({ mention: target.mention, book: work })
    else pick.mutate(work)
  }

  return (
    <section className="book">
      <div className="book-head">
        <BookCover image={b.image} state={b.state} size="large" />
        <div className="book-facts">
          <h2>{b.title}</h2>
          {b.author && <p className="row-note wrap">{b.author}</p>}
          {b.year !== null && <p className="row-note">{b.year}</p>}
          {b.url && (
            <a className="link" href={b.url} target="_blank" rel="noreferrer">
              Open Library
            </a>
          )}
        </div>
      </div>
      <Which
        book={b}
        busy={pick.isPending}
        onPick={(work) => pick.mutate(work)}
        onSearch={() => setPicking({ for: 'book' })}
      />
      {b.mentions.length === 0 ? (
        <p className="hint">No mentions are shown. The ones you hid are left out.</p>
      ) : (
        <ol className="rows book-mentions" aria-label="Mentions">
          {b.mentions.map((m) => (
            <li key={m.id} className="book-mention">
              <MentionRow mention={m} onOpen={() => onOpenMoment(m.episode_id, m.t)} />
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
      )}
      {actions && (
        <Sheet title={actions.episode_title ?? 'Untitled episode'} onClose={() => setActions(null)}>
          <blockquote className="segment-quote">{actions.quote}</blockquote>
          <div className="sheet-actions">
            <button
              type="button"
              className="btn"
              onClick={() => {
                setActions(null)
                change.mutate({ mention: actions, hidden: true })
              }}
            >
              Not a book mention
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => {
                setActions(null)
                setPicking({ for: 'mention', mention: actions })
              }}
            >
              A different book…
            </button>
          </div>
        </Sheet>
      )}
      {picking && (
        <BookPicker
          title={picking.for === 'mention' ? picking.mention.data.title : b.title}
          onPick={onPick}
          onClose={() => setPicking(null)}
        />
      )}
    </section>
  )
}

/** Where the book's lookup stands, and the way to say which book it is. */
function Which({
  book,
  busy,
  onPick,
  onSearch,
}: {
  book: BookDetail
  busy: boolean
  onPick: (work: Work) => void
  onSearch: () => void
}) {
  if (book.state === 'unresolved')
    return (
      <section className="which" aria-label="Which book is this?" aria-busy={busy}>
        <h3>Which book is this?</h3>
        {book.candidates.length > 0 ? (
          <WorkList works={book.candidates.slice(0, 5)} onPick={onPick} />
        ) : (
          <p className="hint">Open Library had nothing close.</p>
        )}
        <button type="button" className="btn" onClick={onSearch}>
          Search Open Library
        </button>
      </section>
    )
  return (
    <p className="hint">
      {book.state === 'pending' && 'Looking it up on Open Library. '}
      <button type="button" className="link" onClick={onSearch}>
        {book.state === 'pending' ? 'Pick the book yourself' : 'Not the right book?'}
      </button>
    </p>
  )
}

/** A mention: its episode, its time, who brought the book up and how, and the quote. */
function MentionRow({ mention: m, onOpen }: { mention: BookMentionRow; onOpen: () => void }) {
  const clock = formatClock(m.t)
  const who = howMentioned(m.data, m.speaker ? [m.speaker] : [])
  return (
    <button
      type="button"
      className="mention-open"
      aria-label={`${m.episode_title ?? 'Untitled episode'}, ${clock}: ${who}. ${m.quote}`}
      onClick={onOpen}
    >
      <span className="mention-episode">
        <Artwork sha={m.artwork} size={48} />
        <span className="row-text">
          <span className="row-note">
            {[m.feed_title, m.published_at && formatDate(m.published_at)]
              .filter(Boolean)
              .join(', ')}
          </span>
          <span className="episode-title">{m.episode_title ?? 'Untitled episode'}</span>
        </span>
      </span>
      <span className="mention-line">
        <span className="stamp">{clock}</span>
        <span className="row-note">{who}</span>
      </span>
      <q>{m.quote}</q>
    </button>
  )
}
