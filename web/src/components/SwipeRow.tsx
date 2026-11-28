import './SwipeRow.css'

import { type ReactNode, useRef, useState } from 'react'

import { capturePointer } from '@/lib/pointer'

/** What a swipe does, and the word shown under the row as it slides. */
export interface SwipeAction {
  label: string
  run: () => void
}

/** How far a row has to slide before letting go runs its action. */
const SWIPE_THRESHOLD_PX = 72
/** Movement before deciding whether a touch is a swipe or a scroll. */
const SLOP_PX = 10

type Gesture =
  { kind: 'pending'; x: number; y: number } | { kind: 'swiping'; x: number } | { kind: 'scrolling' }

/**
 * A list row that slides sideways (docs/ui.md §4.2, §4.5). Swiping left past the threshold runs
 * `left`, swiping right runs `right`; a shorter slide springs back. Vertical movement is left to
 * the page, so the list still scrolls. Every swipe action is also on the episode's screen, for
 * keyboards and screen readers.
 */
export function SwipeRow({
  left,
  right,
  className,
  style,
  children,
}: {
  left?: SwipeAction | undefined
  right?: SwipeAction | undefined
  /** The row's own classes, on the part that slides. */
  className: string
  style?: React.CSSProperties | undefined
  children: ReactNode
}) {
  const gesture = useRef<Gesture | null>(null)
  // A swipe ends with a pointerup, which would also click whatever is under the finger.
  const swallowClick = useRef(false)
  const [dx, setDx] = useState(0)

  const offset = (moved: number) => {
    if (moved < 0 && !left) return 0
    if (moved > 0 && !right) return 0
    // Past the threshold the row still follows, but stiffly.
    const over = Math.abs(moved) - SWIPE_THRESHOLD_PX
    return over > 0 ? Math.sign(moved) * (SWIPE_THRESHOLD_PX + over / 3) : moved
  }

  const end = (e: React.PointerEvent) => {
    const g = gesture.current
    if (g?.kind === 'swiping') {
      swallowClick.current = true
      const moved = offset(e.clientX - g.x)
      if (moved <= -SWIPE_THRESHOLD_PX) left?.run()
      else if (moved >= SWIPE_THRESHOLD_PX) right?.run()
    }
    gesture.current = null
    setDx(0)
  }

  const action = dx < 0 ? left : dx > 0 ? right : undefined
  const armed = Math.abs(dx) >= SWIPE_THRESHOLD_PX

  return (
    <li className="swipe" style={style}>
      {action && (
        <span
          className={`swipe-action ${dx < 0 ? 'left' : 'right'}${armed ? ' armed' : ''}`}
          aria-hidden
        >
          {action.label}
        </span>
      )}
      <div
        className={`swipe-body ${className}${dx ? ' dragging' : ''}`}
        style={dx ? { transform: `translateX(${dx}px)` } : undefined}
        onPointerDown={(e) => {
          swallowClick.current = false
          if (e.button !== 0 || (!left && !right)) return
          gesture.current = { kind: 'pending', x: e.clientX, y: e.clientY }
        }}
        onPointerMove={(e) => {
          const g = gesture.current
          if (!g || g.kind === 'scrolling') return
          if (g.kind === 'pending') {
            const mx = e.clientX - g.x
            const my = e.clientY - g.y
            if (Math.abs(my) > SLOP_PX && Math.abs(my) >= Math.abs(mx)) {
              gesture.current = { kind: 'scrolling' }
            } else if (Math.abs(mx) > SLOP_PX) {
              gesture.current = { kind: 'swiping', x: g.x }
              setDx(offset(mx))
              capturePointer(e.currentTarget, e.pointerId)
            }
            return
          }
          setDx(offset(e.clientX - g.x))
        }}
        onPointerUp={end}
        onPointerCancel={() => {
          gesture.current = null
          setDx(0)
        }}
        onClickCapture={(e) => {
          if (!swallowClick.current) return
          swallowClick.current = false
          e.preventDefault()
          e.stopPropagation()
        }}
      >
        {children}
      </div>
    </li>
  )
}
