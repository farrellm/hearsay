import { createContext, use } from 'react'

import type { EpisodeDetail } from '@/api/client'

/** The sleep timer: pause at a time, or when the episode ends. */
export type Sleep = { kind: 'timer'; endsAt: number } | { kind: 'episode' }

export interface PlayerState {
  /** The loaded episode, playing or not. */
  episode: EpisodeDetail | null
  playing: boolean
  /** Seconds into the episode. */
  time: number
  /** Seconds; the feed's figure until the audio says. */
  duration: number
  /** Seconds, as the audio itself says; null until its metadata arrives. */
  mediaDuration: number | null
  speed: number
  sleep: Sleep | null
  error: string | null
}

export interface LoadOptions {
  /** Start here instead of where playback was. */
  at?: number
  play?: boolean
}

export interface Player extends PlayerState {
  /** Seconds into the episode right now: finer than `time`, which follows the element's
   * `timeupdate` (about 4 a second). For the transcript's marker. */
  now: () => number
  load: (episode: EpisodeDetail, options?: LoadOptions) => void
  toggle: () => void
  seek: (seconds: number) => void
  skip: (delta: number) => void
  setSpeed: (speed: number) => void
  setSleep: (sleep: Sleep | null) => void
  /** Play the next unfinished episode in Up Next, if there is one. */
  next: () => Promise<void>
}

export const SKIP_BACK_S = 15
export const SKIP_FORWARD_S = 30
export const MIN_SPEED = 0.8
export const MAX_SPEED = 3
/** Played this far, an episode counts as finished (design.md §9.1). */
export const FINISHED_AT = 0.95

export const PlayerContext = createContext<Player | null>(null)

export function usePlayer(): Player {
  const player = use(PlayerContext)
  if (!player) throw new Error('usePlayer outside PlayerProvider')
  return player
}
