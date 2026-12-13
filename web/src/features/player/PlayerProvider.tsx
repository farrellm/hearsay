import { useQueryClient } from '@tanstack/react-query'
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react'

import {
  api,
  audioUrl,
  beaconPlayback,
  type EpisodeDetail,
  imageUrl,
  type PlaybackUpdate,
} from '@/api/client'
import { queries } from '@/api/queries'

import {
  FINISHED_AT,
  type LoadOptions,
  type Player,
  PlayerContext,
  type PlayerState,
  SKIP_BACK_S,
  SKIP_FORWARD_S,
  type Sleep,
} from './context'

/** The loaded episode survives a reload (the phone may evict the app in the background). */
const CURRENT_KEY = 'hearsay.current'
const SAVE_EVERY_MS = 10_000

const IDLE: PlayerState = {
  episode: null,
  playing: false,
  time: 0,
  duration: 0,
  mediaDuration: null,
  speed: 1,
  sleep: null,
  error: null,
}

/**
 * The one `<audio>` element and everything about playback (design.md §9). iOS ties the audio
 * session to the element, so it lives for the whole app and only its `src` changes.
 */
export function PlayerProvider({ children }: { children: ReactNode }) {
  const client = useQueryClient()
  const audioRef = useRef<HTMLAudioElement>(null)
  const [state, setState] = useState<PlayerState>(IDLE)
  // What event handlers need right away, without waiting for a render.
  const episodeRef = useRef<EpisodeDetail | null>(null)
  const speedRef = useRef(1)
  const sleepRef = useRef<Sleep | null>(null)
  // A seek asked for before the audio's metadata arrived (iOS loads nothing until play).
  const pendingSeek = useRef<number | null>(null)
  // Whether playback moved since the episode was loaded, so there's a place worth saving.
  const touched = useRef(false)
  const finished = useRef(false)
  const lastSaved = useRef(0)

  const position = useCallback(() => pendingSeek.current ?? audioRef.current?.currentTime ?? 0, [])
  const mediaDuration = useCallback(() => {
    const d = audioRef.current?.duration
    return d !== undefined && Number.isFinite(d) && d > 0 ? d : null
  }, [])
  const duration = useCallback(
    () => mediaDuration() ?? episodeRef.current?.duration_s ?? 0,
    [mediaDuration],
  )

  const save = useCallback(
    (extra: Omit<PlaybackUpdate, 'position_s'> = {}) => {
      const episode = episodeRef.current
      if (!episode || (!touched.current && Object.keys(extra).length === 0)) return
      lastSaved.current = Date.now()
      api.savePlayback(episode.id, { position_s: position(), ...extra }).catch((e: unknown) => {
        console.warn('saving the playback position failed', e)
      })
    },
    [position],
  )

  const markFinished = useCallback(() => {
    if (finished.current) return
    finished.current = true
    const episode = episodeRef.current
    if (!episode) return
    lastSaved.current = Date.now()
    api
      .savePlayback(episode.id, { position_s: position(), finished: true })
      .then(() => {
        void client.invalidateQueries(queries.feeds())
        void client.invalidateQueries(queries.feed(episode.feed_id))
        void client.invalidateQueries(queries.queue())
      })
      .catch((e: unknown) => console.warn('marking the episode played failed', e))
  }, [client, position])

  const play = useCallback(() => {
    const audio = audioRef.current
    if (!audio || !episodeRef.current) return
    touched.current = true
    audio.play().catch((e: unknown) => {
      // A newer load or pause interrupted it: not a failure.
      if (e instanceof DOMException && e.name === 'AbortError') return
      console.warn('play failed', e)
      setState((s) => ({ ...s, playing: false }))
    })
  }, [])

  const load = useCallback(
    (episode: EpisodeDetail, { at, play: start = false }: LoadOptions = {}) => {
      const audio = audioRef.current
      if (!audio) return
      if (episodeRef.current?.id !== episode.id) {
        save()
        const saved = episode.playback
        let from = at ?? saved?.position_s ?? 0
        // A finished episode starts over.
        if (at === undefined && saved?.finished) from = 0
        const speed = saved?.speed ?? episode.default_speed ?? 1
        episodeRef.current = episode
        speedRef.current = speed
        pendingSeek.current = from
        touched.current = at !== undefined
        finished.current = saved?.finished ?? false
        audio.src = audioUrl(episode.id)
        audio.defaultPlaybackRate = speed
        audio.playbackRate = speed
        try {
          localStorage.setItem(CURRENT_KEY, String(episode.id))
        } catch {
          // Private browsing: the episode just won't be restored.
        }
        setState((s) => ({
          ...s,
          episode,
          playing: false,
          time: from,
          duration: episode.duration_s ?? 0,
          mediaDuration: null,
          speed,
          error: null,
        }))
      } else if (at !== undefined) {
        seekTo(at)
      }
      if (start) play()

      function seekTo(t: number) {
        touched.current = true
        if (pendingSeek.current !== null) pendingSeek.current = t
        else if (audio) audio.currentTime = t
        setState((s) => ({ ...s, time: t }))
      }
    },
    [play, save],
  )

  const seek = useCallback(
    (t: number) => {
      const audio = audioRef.current
      if (!audio || !episodeRef.current) return
      const end = duration()
      const to = Math.max(0, end > 0 ? Math.min(t, end) : t)
      touched.current = true
      if (pendingSeek.current !== null) pendingSeek.current = to
      else audio.currentTime = to
      setState((s) => ({ ...s, time: to }))
    },
    [duration],
  )

  const next = useCallback(async () => {
    const current = episodeRef.current?.id
    const queue = await client.query({ ...queries.queue(), staleTime: 0 })
    const at = queue.findIndex((item) => item.id === current)
    const after = at >= 0 ? queue.slice(at + 1) : queue
    const upcoming = after.find((item) => !item.finished && item.id !== current)
    if (!upcoming) return
    const episode = await client.query({ ...queries.episode(upcoming.id), staleTime: 0 })
    load(episode, { play: true })
  }, [client, load])

  // Event handlers of the element. Its own state (playing, time) is the truth, so a pause
  // that came from iOS (a call, Siri) shows as paused, and nothing resumes on its own.
  const handlers = {
    onPlay: () => setState((s) => ({ ...s, playing: true, error: null })),
    onPause: () => {
      setState((s) => ({ ...s, playing: false }))
      save()
      const episode = episodeRef.current
      if (episode) void client.invalidateQueries(queries.episode(episode.id))
    },
    onLoadedMetadata: () => {
      const audio = audioRef.current
      if (!audio) return
      if (pendingSeek.current !== null) {
        audio.currentTime = pendingSeek.current
        pendingSeek.current = null
      }
      audio.playbackRate = speedRef.current
      setState((s) => ({ ...s, duration: duration(), mediaDuration: mediaDuration() }))
    },
    onDurationChange: () =>
      setState((s) => ({ ...s, duration: duration(), mediaDuration: mediaDuration() })),
    onTimeUpdate: () => {
      const audio = audioRef.current
      if (!audio || pendingSeek.current !== null) return
      const t = audio.currentTime
      setState((s) => (s.time === t ? s : { ...s, time: t }))
      const end = duration()
      if (end > 0 && t >= end * FINISHED_AT) markFinished()
      else if (!audio.paused && Date.now() - lastSaved.current >= SAVE_EVERY_MS) save()
      const sleep = sleepRef.current
      if (sleep?.kind === 'timer' && Date.now() >= sleep.endsAt) {
        sleepRef.current = null
        setState((s) => ({ ...s, sleep: null }))
        audio.pause()
      }
    },
    onSeeked: () => {
      const audio = audioRef.current
      const end = duration()
      const session = mediaSession()
      if (!audio || end <= 0 || !session) return
      try {
        session.setPositionState({
          duration: end,
          playbackRate: speedRef.current,
          position: Math.min(audio.currentTime, end),
        })
      } catch {
        // A duration the browser doesn't accept yet.
      }
    },
    onRateChange: () => {
      const audio = audioRef.current
      // iOS resets the rate when it loads a new source; put it back.
      if (audio && audio.playbackRate !== speedRef.current) audio.playbackRate = speedRef.current
    },
    onEnded: () => {
      markFinished()
      if (sleepRef.current?.kind === 'episode') {
        sleepRef.current = null
        setState((s) => ({ ...s, sleep: null }))
        return
      }
      next().catch((e: unknown) => console.warn('playing the next episode failed', e))
    },
    onError: () => {
      if (!episodeRef.current) return
      setState((s) => ({
        ...s,
        playing: false,
        error: "Couldn't play this episode. Check that Tailscale is connected, then try again.",
      }))
    },
  }

  const controls = useMemo(
    () => ({
      load,
      seek,
      next,
      now: position,
      toggle: () => {
        const audio = audioRef.current
        if (!audio) return
        if (audio.paused) play()
        else audio.pause()
      },
      skip: (delta: number) => seek(position() + delta),
      setSpeed: (speed: number) => {
        const audio = audioRef.current
        speedRef.current = speed
        if (audio) {
          audio.defaultPlaybackRate = speed
          audio.playbackRate = speed
        }
        setState((s) => ({ ...s, speed }))
        save({ speed })
      },
      setSleep: (sleep: Sleep | null) => {
        sleepRef.current = sleep
        setState((s) => ({ ...s, sleep }))
      },
    }),
    [load, next, play, position, save, seek],
  )

  // Bring back the episode that was loaded, paused where it was.
  const restored = useRef(false)
  useEffect(() => {
    if (restored.current) return
    restored.current = true
    let id: number
    try {
      id = Number(localStorage.getItem(CURRENT_KEY))
    } catch {
      return
    }
    if (!Number.isInteger(id) || id <= 0) return
    client
      .query(queries.episode(id))
      .then((episode) => {
        if (!episodeRef.current) load(episode)
      })
      .catch(() => {
        try {
          localStorage.removeItem(CURRENT_KEY)
        } catch {
          // Nothing to clean up.
        }
      })
  }, [client, load])

  // Save the place when the app goes to the background or the page closes: iOS may never
  // run the page again.
  useEffect(() => {
    const leave = () => {
      const episode = episodeRef.current
      if (!episode || !touched.current || document.visibilityState === 'visible') return
      beaconPlayback(episode.id, { position_s: position() })
    }
    window.addEventListener('pagehide', leave)
    document.addEventListener('visibilitychange', leave)
    return () => {
      window.removeEventListener('pagehide', leave)
      document.removeEventListener('visibilitychange', leave)
    }
  }, [position])

  useMediaSession(state, controls, audioRef)

  const player: Player = useMemo(() => ({ ...state, ...controls }), [state, controls])

  return (
    <PlayerContext value={player}>
      {children}
      {/* Spoken-word audio; the transcript is the captions (Phase 2). */}
      <audio ref={audioRef} preload="metadata" {...handlers}>
        <track kind="captions" />
      </audio>
    </PlayerContext>
  )
}

/** The lock screen and Control Center (design.md §9.2): what's playing, and its buttons. */
function useMediaSession(
  state: PlayerState,
  controls: Pick<Player, 'seek' | 'skip' | 'next' | 'toggle'>,
  audioRef: React.RefObject<HTMLAudioElement | null>,
) {
  const { episode, playing, duration, speed } = state

  useEffect(() => {
    const session = mediaSession()
    if (!session) return
    if (!episode) {
      session.metadata = null
      return
    }
    const artwork = episode.artwork
      ? [{ src: imageUrl(episode.artwork, 512), sizes: '512x512', type: 'image/webp' }]
      : []
    session.metadata = new MediaMetadata({
      title: episode.title ?? 'Untitled episode',
      artist: episode.feed_title ?? '',
      album: episode.feed_title ?? '',
      artwork,
    })
  }, [episode])

  useEffect(() => {
    const session = mediaSession()
    if (!session) return
    const audio = () => audioRef.current
    const actions: [MediaSessionAction, MediaSessionActionHandler][] = [
      ['play', () => void audio()?.play()],
      ['pause', () => audio()?.pause()],
      ['seekbackward', (d) => controls.skip(-(d.seekOffset ?? SKIP_BACK_S))],
      ['seekforward', (d) => controls.skip(d.seekOffset ?? SKIP_FORWARD_S)],
      ['seekto', (d) => d.seekTime !== undefined && controls.seek(d.seekTime)],
      ['previoustrack', () => controls.seek(0)],
      ['nexttrack', () => void controls.next()],
    ]
    for (const [action, handler] of actions) {
      try {
        session.setActionHandler(action, handler)
      } catch {
        // This browser doesn't offer that action.
      }
    }
    return () => {
      for (const [action] of actions) {
        try {
          session.setActionHandler(action, null)
        } catch {
          // As above.
        }
      }
    }
  }, [controls, audioRef])

  useEffect(() => {
    const session = mediaSession()
    if (!session) return
    session.playbackState = episode ? (playing ? 'playing' : 'paused') : 'none'
    const t = audioRef.current?.currentTime ?? 0
    if (episode && duration > 0 && 'setPositionState' in session) {
      try {
        session.setPositionState({ duration, playbackRate: speed, position: Math.min(t, duration) })
      } catch {
        // A duration the browser doesn't accept yet.
      }
    }
  }, [episode, playing, duration, speed, audioRef])
}

function mediaSession(): MediaSession | null {
  return 'mediaSession' in navigator ? navigator.mediaSession : null
}
