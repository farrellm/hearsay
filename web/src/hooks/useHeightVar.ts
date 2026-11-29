import { type RefObject, useLayoutEffect } from 'react'

/** Keep a CSS variable on the root (`--dock-h`) at an element's height, for things placed
 * against it: the find bar under the header, Back to now above the dock. */
export function useHeightVar(ref: RefObject<HTMLElement | null>, name: `--${string}`) {
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const root = document.documentElement.style
    const set = () => root.setProperty(name, `${Math.round(el.getBoundingClientRect().height)}px`)
    set()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(set)
    observer.observe(el)
    return () => {
      observer.disconnect()
      root.removeProperty(name)
    }
  }, [ref, name])
}
