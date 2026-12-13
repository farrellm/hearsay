import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { GRIDLOCK, gridlockDetail } from '@/test/fixtures'
import { mockApi, sentJson } from '@/test/mockApi'
import { renderApp } from '@/test/render'

const KEY = 'BElp' + 'A'.repeat(83) // 65 bytes, base64url
const SUB = {
  endpoint: 'https://push.example/sub/1',
  keys: { p256dh: 'BPublic', auth: 'secret' },
}

/** An installed app whose browser can do Web Push, with permission still to ask for. */
function pushCapable(permission: NotificationPermission = 'default') {
  let subscribed = false
  const subscription = {
    endpoint: SUB.endpoint,
    toJSON: () => SUB,
    unsubscribe: vi.fn<() => Promise<boolean>>(() => {
      subscribed = false
      return Promise.resolve(true)
    }),
  }
  const pushManager = {
    getSubscription: () => Promise.resolve(subscribed ? subscription : null),
    subscribe: vi.fn<(options: unknown) => Promise<typeof subscription>>(() => {
      subscribed = true
      return Promise.resolve(subscription)
    }),
  }
  const registration = { pushManager }
  const sw = Object.assign(new EventTarget(), {
    ready: Promise.resolve(registration),
    getRegistration: () => Promise.resolve(registration),
  })
  Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: sw })
  const requestPermission = vi.fn<() => Promise<NotificationPermission>>(() => {
    Notification.permission = 'granted'
    return Promise.resolve('granted')
  })
  const Notification = { permission, requestPermission }
  vi.stubGlobal('Notification', Notification)
  vi.stubGlobal('PushManager', Object)
  return { pushManager, subscription, requestPermission, sw }
}

afterEach(() => {
  Reflect.deleteProperty(navigator, 'serviceWorker')
})

describe('Notifications', () => {
  it('turns them on for this device from Settings, and off again', async () => {
    const push = pushCapable()
    const fetchMock = mockApi({
      'GET /api/push': () => ({ public_key: KEY }),
      'POST /api/push/subscribe': () => ({ subscribed: true }),
      'POST /api/push/unsubscribe': () => ({ unsubscribed: true }),
    })
    renderApp()
    await userEvent.click(screen.getByRole('button', { name: 'Settings' }))
    const toggle = await screen.findByRole('checkbox', { name: 'Notifications on this device' })
    expect(toggle).not.toBeChecked()

    await userEvent.click(toggle)
    expect(push.requestPermission).toHaveBeenCalled()
    await vi.waitFor(() => expect(toggle).toBeChecked())
    expect(sentJson(fetchMock, 'POST /api/push/subscribe')).toEqual(SUB)
    expect(push.pushManager.subscribe).toHaveBeenCalledWith({
      userVisibleOnly: true,
      applicationServerKey: expect.objectContaining({ length: 65 }) as unknown,
    })

    await userEvent.click(toggle)
    await vi.waitFor(() => expect(toggle).not.toBeChecked())
    expect(sentJson(fetchMock, 'POST /api/push/unsubscribe')).toEqual({ endpoint: SUB.endpoint })
    expect(push.subscription.unsubscribe).toHaveBeenCalled()
  })

  it('says how to get them where the browser can’t yet', async () => {
    mockApi()
    renderApp()
    await userEvent.click(screen.getByRole('button', { name: 'Settings' }))
    expect(
      await screen.findByText(/add Hearsay to your Home Screen: tap Share/),
    ).toBeInTheDocument()
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
  })

  it('says when they were refused', async () => {
    pushCapable('denied')
    mockApi()
    renderApp()
    await userEvent.click(screen.getByRole('button', { name: 'Settings' }))
    expect(
      await screen.findByText('Notifications for Hearsay are turned off in Settings.'),
    ).toBeInTheDocument()
  })

  it('a show asks for its new transcripts, turning this device on too', async () => {
    const push = pushCapable()
    let notify = false
    const fetchMock = mockApi({
      'GET /api/feeds': () => [GRIDLOCK],
      'GET /api/feeds/1': () => gridlockDetail({ notify }),
      'PATCH /api/feeds/1': () => {
        notify = true
        return gridlockDetail({ notify }).feed
      },
      'GET /api/push': () => ({ public_key: KEY }),
      'POST /api/push/subscribe': () => ({ subscribed: true }),
    })
    renderApp()
    await userEvent.click(await screen.findByRole('button', { name: /Gridlock/ }))
    await userEvent.click(await screen.findByRole('button', { name: 'Show settings' }))
    const sheet = screen.getByRole('dialog', { name: 'Show settings' })
    const box = within(sheet).getByRole('checkbox', {
      name: 'Tell me when new episodes are transcribed',
    })
    expect(box).not.toBeChecked()
    await userEvent.click(box)
    await vi.waitFor(() => expect(box).toBeChecked())
    expect(push.requestPermission).toHaveBeenCalled()
    expect(sentJson(fetchMock, 'POST /api/push/subscribe')).toEqual(SUB)
    expect(sentJson(fetchMock, 'PATCH /api/feeds/1')).toEqual({ notify: true })
  })

  it('a tapped notification opens its episode', async () => {
    const push = pushCapable()
    mockApi()
    renderApp()
    push.sw.dispatchEvent(new MessageEvent('message', { data: { type: 'open', url: '/e/3' } }))
    await vi.waitFor(() => expect(window.location.pathname).toBe('/e/3'))
  })
})
