import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, type Feed } from '@/api/client'
import { queries } from '@/api/queries'
import { disablePush, enablePush, isInstalled, pushQuery, type PushState } from '@/lib/push'

/** Why this device can't show notifications, or null when it can. */
function obstacle(state: PushState | undefined): string | null {
  if (state === 'unsupported')
    return isInstalled()
      ? "This device can't show notifications from Hearsay."
      : 'To get notifications, add Hearsay to your Home Screen: tap Share, then Add to Home Screen.'
  if (state === 'blocked') return 'Notifications for Hearsay are turned off in Settings.'
  return null
}

/**
 * Notifications on this device (Settings): new episodes from the shows that ask for them, the
 * budget, and shows that stop updating (docs/ui.md §5.2).
 */
export function DeviceNotifications() {
  const client = useQueryClient()
  const state = useQuery(pushQuery())
  const toggle = useMutation({
    mutationFn: (on: boolean) => (on ? enablePush() : disablePush()),
    onSuccess: (next) => client.setQueryData(pushQuery().queryKey, next),
  })
  if (!state.data) return null
  const blocked = obstacle(state.data)
  return (
    <div className="settings-row">
      <div>
        <p>On this device</p>
        <p className="row-note">
          {blocked ??
            'New episodes from the shows you choose, the monthly budget, and shows that stop updating.'}
        </p>
        {toggle.error && (
          <p className="row-note alert" role="alert">
            {toggle.error.message}
          </p>
        )}
      </div>
      {!blocked && (
        <input
          type="checkbox"
          className="switch"
          aria-label="Notifications on this device"
          checked={state.data === 'on'}
          disabled={toggle.isPending}
          onChange={(e) => toggle.mutate(e.target.checked)}
        />
      )}
    </div>
  )
}

/**
 * A show's "Tell me when new episodes are transcribed" (docs/ui.md §4.7). Turning it on also
 * turns notifications on for this device, since that has to be asked for from a tap.
 */
export function ShowNotifications({ feed }: { feed: Feed }) {
  const client = useQueryClient()
  const state = useQuery(pushQuery())
  const change = useMutation({
    mutationFn: async (notify: boolean) => {
      if (notify && state.data === 'off') {
        client.setQueryData(pushQuery().queryKey, await enablePush())
      }
      return api.updateFeed(feed.id, { notify })
    },
    onSettled: () => client.invalidateQueries(queries.feeds()),
  })
  const notify = change.isPending ? change.variables : feed.notify
  const blocked = obstacle(state.data)
  return (
    <fieldset>
      <legend>Notifications</legend>
      <label className="choice">
        <input
          type="checkbox"
          checked={notify}
          disabled={change.isPending}
          onChange={(e) => change.mutate(e.target.checked)}
        />
        <span>Tell me when new episodes are transcribed</span>
      </label>
      {notify && blocked && <p className="row-note wrap">{blocked}</p>}
      {change.error && (
        <p className="row-note alert wrap" role="alert">
          {change.error.message}
        </p>
      )}
    </fieldset>
  )
}
