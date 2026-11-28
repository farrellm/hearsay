import { fireEvent } from '@testing-library/react'
import { vi } from 'vitest'

// jsdom has no media playback: these stand in for the parts of HTMLMediaElement the player
// uses, and fire the events a browser would.

interface MediaState {
  paused: boolean
  currentTime: number
  duration: number
}

const states = new WeakMap<HTMLMediaElement, MediaState>()

function stateOf(el: HTMLMediaElement): MediaState {
  let state = states.get(el)
  if (!state) {
    state = { paused: true, currentTime: 0, duration: Number.NaN }
    states.set(el, state)
  }
  return state
}

export function installMediaStubs() {
  const proto = HTMLMediaElement.prototype
  Object.defineProperty(proto, 'paused', {
    configurable: true,
    get(this: HTMLMediaElement) {
      return stateOf(this).paused
    },
  })
  Object.defineProperty(proto, 'currentTime', {
    configurable: true,
    get(this: HTMLMediaElement) {
      return stateOf(this).currentTime
    },
    set(this: HTMLMediaElement, t: number) {
      stateOf(this).currentTime = t
    },
  })
  Object.defineProperty(proto, 'duration', {
    configurable: true,
    get(this: HTMLMediaElement) {
      return stateOf(this).duration
    },
  })
  vi.spyOn(proto, 'play').mockImplementation(function (this: HTMLMediaElement) {
    if (stateOf(this).paused) {
      stateOf(this).paused = false
      fireEvent.play(this)
    }
    return Promise.resolve()
  })
  vi.spyOn(proto, 'pause').mockImplementation(function (this: HTMLMediaElement) {
    if (stateOf(this).paused) return
    stateOf(this).paused = true
    fireEvent.pause(this)
  })
  vi.spyOn(proto, 'load').mockImplementation(() => undefined)
}

/** The app's one audio element. */
export function audio(): HTMLAudioElement {
  const el = document.querySelector('audio')
  if (!el) throw new Error('no <audio> element')
  return el
}

/** The audio's metadata arrives, as after the browser fetched the start of the file. */
export function metadataLoaded(duration: number) {
  const el = audio()
  stateOf(el).duration = duration
  fireEvent.loadedMetadata(el)
}

/** Playback reaches `t`. */
export function playTo(t: number) {
  const el = audio()
  stateOf(el).currentTime = t
  fireEvent.timeUpdate(el)
}

/** The episode plays to its end. */
export function playToEnd() {
  const el = audio()
  stateOf(el).currentTime = stateOf(el).duration
  stateOf(el).paused = true
  fireEvent.timeUpdate(el)
  fireEvent.pause(el)
  fireEvent.ended(el)
}
