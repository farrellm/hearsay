import './books.css'

import { useQuery } from '@tanstack/react-query'

import type { BookSort, BookSummary, EntityKind } from '@/api/client'
import { queries } from '@/api/queries'

import { BookCover } from './BookCover'
import { ENTITY_KINDS, howOften, howOftenNamed, mediaNote, SEGMENTS } from './mention'

const SORTS: { sort: BookSort; label: string }[] = [
  { sort: 'recent', label: 'Recent' },
  { sort: 'mentions', label: 'Most mentioned' },
]

/** The Books tab (docs/ui.md §4.4): every book mentioned across the library, or with the
 * segments, every film and the like, or every person, by their newest mention or by how many
 * episodes mention them. The segment and the sort live with the shell, so they're still there
 * when you come back from a book. */
export function BooksScreen({
  kind,
  onKind,
  sort,
  onSort,
  onOpen,
}: {
  kind: EntityKind
  onKind: (kind: EntityKind) => void
  sort: BookSort
  onSort: (sort: BookSort) => void
  onOpen: (id: number) => void
}) {
  const list = useQuery(queries.entities(kind, sort))
  const segment = SEGMENTS[kind]

  return (
    <section className="books">
      <div className="books-tools">
        <div className="segmented" role="group" aria-label="Show">
          {ENTITY_KINDS.map((k) => (
            <button key={k} type="button" aria-pressed={kind === k} onClick={() => onKind(k)}>
              {SEGMENTS[k].label}
            </button>
          ))}
        </div>
        <div className="segmented" role="group" aria-label="Sort">
          {SORTS.map((s) => (
            <button
              key={s.sort}
              type="button"
              aria-pressed={sort === s.sort}
              onClick={() => onSort(s.sort)}
            >
              {s.label}
            </button>
          ))}
        </div>
      </div>
      {list.isPending ? (
        <p className="loading">Loading</p>
      ) : list.isError ? (
        <p className="hint alert" role="alert">
          Couldn't load the {segment.label.toLowerCase()}: {list.error.message}
        </p>
      ) : list.data.length === 0 ? (
        <section className="empty">
          <h2>{segment.empty[0]}</h2>
          <p>{segment.empty[1]}</p>
        </section>
      ) : (
        <ol className="rows">
          {list.data.map((e) => (
            <li key={e.id}>
              <button type="button" className="row book-row" onClick={() => onOpen(e.id)}>
                {kind === 'book' && <BookCover image={e.image} state={e.state} size="small" />}
                <EntityText entity={e} kind={kind} />
              </button>
            </li>
          ))}
        </ol>
      )}
    </section>
  )
}

function EntityText({ entity: e, kind }: { entity: BookSummary; kind: EntityKind }) {
  const note = kind === 'media' ? mediaNote(e.type, e.author) : e.author
  return (
    <span className="row-text">
      <span className="book-title">{e.title}</span>
      {note && <span className="row-note">{note}</span>}
      <span className="row-note">{kind === 'book' ? howOften(e) : howOftenNamed(e, kind)}</span>
    </span>
  )
}
