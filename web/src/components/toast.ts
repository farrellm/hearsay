import { createContext, use } from 'react'

/** A button on a toast: "Undo". */
export interface ToastAction {
  label: string
  run: () => void
}

export type ShowToast = (message: string, action?: ToastAction) => void

export const ToastContext = createContext<ShowToast>(() => undefined)

/** Show a toast named after what just happened: "Subscribed to Gridlock", or "Hidden" with
 * Undo. */
export function useToast(): ShowToast {
  return use(ToastContext)
}
