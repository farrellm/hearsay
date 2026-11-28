/** Keep a pointer's events coming to `el` even when it leaves. The pointer may already be gone
 * (lifted, or cancelled by the browser), in which case there is nothing to capture. */
export function capturePointer(el: Element, pointerId: number) {
  try {
    el.setPointerCapture(pointerId)
  } catch {
    // NotFoundError: no active pointer with this id.
  }
}
