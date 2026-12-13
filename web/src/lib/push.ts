// Web Push on this device (design.md §9.2). iOS delivers notifications only to Hearsay
// installed to the home screen, and only asks for permission from a tap.

import { queryOptions } from '@tanstack/react-query'

import { api } from '@/api/client'

export type PushState =
  | 'unsupported' // no service worker or Push API (or, on iOS, not installed)
  | 'blocked' // permission refused, in Settings
  | 'off'
  | 'on'

/** Running as an installed home-screen app. */
export function isInstalled(): boolean {
  const nav = navigator as Navigator & { standalone?: boolean }
  return (
    nav.standalone === true ||
    (typeof matchMedia === 'function' && matchMedia('(display-mode: standalone)').matches)
  )
}

function supported(): boolean {
  return 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window
}

async function pushState(): Promise<PushState> {
  if (!supported()) return 'unsupported'
  if (Notification.permission === 'denied') return 'blocked'
  // No worker registered (the dev server): nothing could show a notification.
  const reg = await navigator.serviceWorker.getRegistration()
  if (!reg) return 'unsupported'
  const sub = await reg.pushManager.getSubscription()
  return sub && Notification.permission === 'granted' ? 'on' : 'off'
}

/** This device's push state, cached like a server read (it isn't one, so not in `queries`). */
export const pushQuery = () => queryOptions({ queryKey: ['push'], queryFn: pushState })

/** Ask for permission (call it from a tap) and subscribe this device. */
export async function enablePush(): Promise<PushState> {
  const permission = await Notification.requestPermission()
  if (permission !== 'granted') return permission === 'denied' ? 'blocked' : 'off'
  const reg = await navigator.serviceWorker.ready
  const { public_key } = await api.pushKey()
  const sub =
    (await reg.pushManager.getSubscription()) ??
    (await reg.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: base64UrlBytes(public_key),
    }))
  await api.pushSubscribe(sub.toJSON())
  return 'on'
}

export async function disablePush(): Promise<PushState> {
  const sub = await (await navigator.serviceWorker.ready).pushManager.getSubscription()
  if (sub) {
    await api.pushUnsubscribe(sub.endpoint)
    await sub.unsubscribe()
  }
  return 'off'
}

function base64UrlBytes(value: string): Uint8Array<ArrayBuffer> {
  const b64 = value.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (value.length % 4)) % 4)
  const raw = atob(b64)
  const out = new Uint8Array(raw.length)
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i)
  return out
}
