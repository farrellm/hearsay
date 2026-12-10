import './books.css'

import { useQuery } from '@tanstack/react-query'

import type { BookSort } from '@/api/client'
import { queries } from '@/api/queries'

import { BookCover } from './BookCover'
import { howOften } from './mention'

const SORTS: { sort: BookSort; label: string }[] = [
  { sort: 'recent', label: 'Recent' },
  { sort: 'mentions', label: 'Most mentioned' },
]

/** The Books tab (docs/ui.md §4.4): every book mentioned across the library, by its newest
 * mention or by how many episodes mention it. The sort lives with the shell, so it's still
 * there when you come back from a book. */
export function BooksScreen({
  sort,
  onSort,
  onOpenBook,
}: {
  sort: BookSort
  onSort: (sort: BookSort) => void
  onOpenBook: (id: number) => void
}) {
  const books = useQuery(queries.books(sort))

  if (books.isPending) return <p className="loading">Loading</p>
  if (books.isError)
    return (
      <p className="hint alert" role="alert">
        Couldn't load the books: {books.error.message}
      </p>
    )
  if (books.data.length === 0)
    return (
      <section className="empty">
        <h2>No books yet</h2>
        <p>Books mentioned in episodes will be listed here.</p>
      </section>
    )

  return (
    <section className="books">
      <div className="books-tools">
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
      <ol className="rows">
        {books.data.map((b) => (
          <li key={b.id}>
            <button type="button" className="row book-row" onClick={() => onOpenBook(b.id)}>
              <BookCover image={b.image} state={b.state} size="small" />
              <span className="row-text">
                <span className="book-title">{b.title}</span>
                {b.author && <span className="row-note">{b.author}</span>}
                <span className="row-note">{howOften(b)}</span>
              </span>
            </button>
          </li>
        ))}
      </ol>
    </section>
  )
}
