import { fireEvent } from '@testing-library/react'
import { vi } from 'vitest'

// jsdom has pointer events but no pointer capture or layout. These fill in enough for the
// swipe and drag gestures.

export function installPointerStubs() {
  const proto = HTMLElement.prototype
  proto.setPointerCapture = () => undefined
  proto.releasePointerCapture = () => undefined
  proto.hasPointerCapture = () => false
}

const pointer = { pointerId: 1, button: 0, pointerType: 'touch' }

/** Slide a row sideways by `dx` px and let go, as a finger would. */
export function swipe(row: HTMLElement, dx: number) {
  fireEvent.pointerDown(row, { ...pointer, clientX: 200, clientY: 100 })
  for (const step of [0.25, 0.5, 1])
    fireEvent.pointerMove(row, { ...pointer, clientX: 200 + dx * step, clientY: 102 })
  fireEvent.pointerUp(row, { ...pointer, clientX: 200 + dx, clientY: 102 })
}

/** Drag a handle down by `dy` px (up if negative) and let go. */
export function drag(handle: HTMLElement, dy: number) {
  fireEvent.pointerDown(handle, { ...pointer, clientX: 20, clientY: 300 })
  fireEvent.pointerMove(handle, { ...pointer, clientX: 20, clientY: 300 + dy / 2 })
  fireEvent.pointerMove(handle, { ...pointer, clientX: 20, clientY: 300 + dy })
  fireEvent.pointerUp(handle, { ...pointer, clientX: 20, clientY: 300 + dy })
}

/** Give a list's rows a height each, stacked from the top, as a browser would lay them out. */
export function layOutRows(list: HTMLElement, height: number) {
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
    this: HTMLElement,
  ) {
    const index = this.parentElement === list ? Array.from(list.children).indexOf(this) : 0
    return DOMRect.fromRect({ x: 0, y: index * height, width: 375, height })
  })
}
