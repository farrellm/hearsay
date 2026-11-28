import { type CSSProperties, useRef, useState } from 'react'

import { capturePointer } from '@/lib/pointer'

interface Drag {
  from: number
  startY: number
  dy: number
  /** Where each row was when the drag began. */
  rows: { top: number; height: number }[]
  /** Let go; the rows hold still until the new order arrives. */
  dropped: boolean
}

/**
 * Drag a row's handle to move it (docs/ui.md §4.5). While dragging, the row follows the finger
 * and the rows it passes step aside; letting go calls `onMove` with the new order. The handle's
 * arrow keys move its row one place.
 */
export function useReorder(ids: number[], onMove: (ids: number[]) => void) {
  const listRef = useRef<HTMLOListElement>(null)
  const [drag, setDrag] = useState<Drag | null>(null)

  // A dropped row keeps its place on screen until the list arrives in its new order.
  const order = ids.join(',')
  const [seen, setSeen] = useState(order)
  if (seen !== order) {
    setSeen(order)
    if (drag?.dropped) setDrag(null)
  }

  const move = (from: number, to: number) => {
    const next = [...ids]
    const [id] = next.splice(from, 1)
    if (id === undefined || from === to) return false
    next.splice(to, 0, id)
    onMove(next)
    return true
  }

  // The gesture as it happens, for handlers that run before React has rendered the last move.
  const live = useRef<Drag | null>(null)
  const update = (next: Drag | null) => {
    live.current = next
    setDrag(next)
  }

  const handle = (index: number) => ({
    onPointerDown: (e: React.PointerEvent<HTMLElement>) => {
      if (e.button !== 0 || live.current) return
      // The row under the handle would take this as the start of a swipe.
      e.stopPropagation()
      const rows = Array.from(listRef.current?.children ?? [], (li) => {
        const r = li.getBoundingClientRect()
        return { top: r.top, height: r.height }
      })
      update({ from: index, startY: e.clientY, dy: 0, rows, dropped: false })
      capturePointer(e.currentTarget, e.pointerId)
    },
    onPointerMove: (e: React.PointerEvent<HTMLElement>) => {
      const d = live.current
      if (d) update({ ...d, dy: e.clientY - d.startY })
    },
    onPointerUp: (e: React.PointerEvent<HTMLElement>) => {
      const d = live.current
      if (!d) return
      const last = { ...d, dy: e.clientY - d.startY }
      live.current = null
      setDrag(move(last.from, target(last)) ? { ...last, dropped: true } : null)
    },
    onPointerCancel: () => update(null),
    onKeyDown: (e: React.KeyboardEvent<HTMLElement>) => {
      const to = e.key === 'ArrowUp' ? index - 1 : e.key === 'ArrowDown' ? index + 1 : null
      if (to === null || to < 0 || to >= ids.length) return
      e.preventDefault()
      move(index, to)
    },
  })

  const rowStyle = (index: number): CSSProperties | undefined => {
    if (!drag) return undefined
    const to = target(drag)
    const height = drag.rows[drag.from]?.height ?? 0
    if (index === drag.from)
      return { transform: `translateY(${drag.dy}px)`, zIndex: 1, transition: 'none' }
    if (drag.from < to && index > drag.from && index <= to)
      return { transform: `translateY(${-height}px)` }
    if (to < drag.from && index >= to && index < drag.from)
      return { transform: `translateY(${height}px)` }
    return undefined
  }

  return {
    listRef,
    handle,
    rowStyle,
    /** Rows slide aside only while a drag is live, never as the new order lands. */
    moving: drag !== null && !drag.dropped,
    lifted: drag?.from ?? null,
  }
}

/**
 * Where the dragged row would land. A row above steps down once the dragged row's top edge
 * passes its middle; a row below steps up once the dragged row's bottom edge does.
 */
function target(drag: Drag): number {
  const row = drag.rows[drag.from]
  if (!row) return drag.from
  const top = row.top + drag.dy
  const bottom = top + row.height
  const above = drag.rows.slice(0, drag.from).filter((r) => middle(r) > top).length
  const below = drag.rows.slice(drag.from + 1).filter((r) => middle(r) < bottom).length
  return drag.from - above + below
}

function middle(row: { top: number; height: number }): number {
  return row.top + row.height / 2
}
