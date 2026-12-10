import { type ReactNode, useCallback, useState } from 'react'

import { useAutoDismiss } from '@/hooks/useAutoDismiss'

import { type ToastAction, ToastContext } from './toast'

const TOAST_MS = 4000

/** One toast at a time, above the tab bar, for 4 s (docs/ui.md §5.2), maybe with an action
 * such as Undo. */
export function ToastProvider({ children }: { children: ReactNode }) {
  const [toast, setToast] = useState<{
    message: string
    action: ToastAction | undefined
    key: number
  } | null>(null)
  useAutoDismiss(toast, TOAST_MS, () => setToast(null))
  const show = useCallback(
    (message: string, action?: ToastAction) => setToast({ message, action, key: Date.now() }),
    [],
  )

  return (
    <ToastContext value={show}>
      {children}
      <div className="toast-region" role="status" aria-live="polite">
        {toast && (
          <p className="toast" key={toast.key}>
            {toast.message}
            {toast.action && (
              <button
                type="button"
                className="toast-action"
                onClick={() => {
                  toast.action?.run()
                  setToast(null)
                }}
              >
                {toast.action.label}
              </button>
            )}
          </p>
        )}
      </div>
    </ToastContext>
  )
}
