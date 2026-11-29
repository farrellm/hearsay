import { useEffect, useRef } from 'react'

/** Find in transcript (docs/ui.md §4.1): it stays at the top while you step through the
 * matches. Enter goes to the next, Shift+Enter the previous, Escape closes it. */
export function FindBar({
  query,
  at,
  count,
  onQuery,
  onMove,
  onClose,
}: {
  query: string
  at: number
  count: number
  onQuery: (query: string) => void
  onMove: (step: 1 | -1) => void
  onClose: () => void
}) {
  const input = useRef<HTMLInputElement>(null)
  useEffect(() => input.current?.focus(), [])
  const status = !query.trim() ? '' : count === 0 ? 'No matches' : `${at + 1} of ${count}`

  return (
    <div className="find-bar" role="search">
      <input
        ref={input}
        className="text-field"
        type="search"
        aria-label="Find in transcript"
        placeholder="Find in transcript"
        enterKeyHint="search"
        value={query}
        onChange={(e) => onQuery(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') {
            e.preventDefault()
            onMove(e.shiftKey ? -1 : 1)
          } else if (e.key === 'Escape') {
            e.preventDefault()
            onClose()
          }
        }}
      />
      <span className="find-status" role="status">
        {status}
      </span>
      <button
        type="button"
        className="control"
        aria-label="Previous match"
        disabled={count === 0}
        onClick={() => onMove(-1)}
      >
        <Chevron up />
      </button>
      <button
        type="button"
        className="control"
        aria-label="Next match"
        disabled={count === 0}
        onClick={() => onMove(1)}
      >
        <Chevron />
      </button>
      <button type="button" className="btn quiet small" onClick={onClose}>
        Done
      </button>
    </div>
  )
}

function Chevron({ up = false }: { up?: boolean }) {
  return (
    <svg viewBox="0 0 24 24" aria-hidden style={up ? { transform: 'scaleY(-1)' } : undefined}>
      <path
        d="M6 9.5l6 6 6-6"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  )
}
