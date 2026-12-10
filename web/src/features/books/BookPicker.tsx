import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'

import type { Work } from '@/api/client'
import { queries } from '@/api/queries'
import { Sheet } from '@/components/Sheet'
import { useDebounced } from '@/hooks/useDebounced'

const DEBOUNCE_MS = 400

/** Which book this is (docs/ui.md §4.4): Open Library searched for what you type, starting
 * from the title as mentioned. */
export function BookPicker({
  title,
  onPick,
  onClose,
}: {
  title: string
  onPick: (work: Work) => void
  onClose: () => void
}) {
  const [query, setQuery] = useState(title)
  const term = useDebounced(query.trim(), DEBOUNCE_MS)
  const works = useQuery(queries.lookupBooks(term))

  let body: React.ReactNode = null
  if (term === '') body = null
  else if (works.isError)
    body = (
      <p className="hint alert" role="alert">
        {works.error.message}. Try again in a while.
      </p>
    )
  else if (works.data === undefined) body = <p className="loading">Loading</p>
  else if (works.data.length === 0)
    body = <p className="hint">Nothing on Open Library matched “{term}”.</p>
  else body = <WorkList works={works.data} onPick={onPick} />

  return (
    <Sheet title="Which book is this?" onClose={onClose}>
      <input
        className="text-field picker-field"
        type="search"
        enterKeyHint="search"
        aria-label="Search Open Library"
        placeholder="Title, author or both"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      {body}
    </Sheet>
  )
}

/** Works to pick from: title, author and year. */
export function WorkList({ works, onPick }: { works: Work[]; onPick: (work: Work) => void }) {
  return (
    <ul className="rows works">
      {works.map((w) => {
        const by = [w.author, w.year].filter((x) => x !== null).join(', ')
        return (
          <li key={w.ref}>
            <button
              type="button"
              className="row"
              aria-label={by ? `${w.title}, ${by}` : w.title}
              onClick={() => onPick(w)}
            >
              <span className="row-text">
                <span className="book-title">{w.title}</span>
                <span className="row-note">{by === '' ? 'Unknown author' : by}</span>
              </span>
            </button>
          </li>
        )
      })}
    </ul>
  )
}
