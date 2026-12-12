import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { type Ad, api, type Chapter } from '@/api/client'
import { queries } from '@/api/queries'
import { Sheet } from '@/components/Sheet'
import { useToast } from '@/components/toast'
import { formatClock, formatSpeed } from '@/lib/format'

import {
  MAX_SPEED,
  MIN_SPEED,
  type Player,
  SKIP_BACK_S,
  SKIP_FORWARD_S,
  type Sleep,
  usePlayer,
} from './context'

/** The player's controls, docked at the bottom of the episode screen (docs/ui.md §4.1). */
export function Controls() {
  const player = usePlayer()
  const [sheet, setSheet] = useState<'speed' | 'sleep' | null>(null)
  const { episode, time, duration, playing, speed, sleep } = player
  // The episode as it is now: a scan may have found its ads and chapters since it was loaded.
  const fresh = useQuery({ ...queries.episode(episode?.id ?? 0), enabled: !!episode }).data
  if (!episode) return null
  const { chapters, ads } = fresh?.id === episode.id ? fresh : episode
  const ad = adAt(ads, time)

  return (
    <div className="controls">
      {player.error && (
        <p className="player-error" role="alert">
          {player.error}
        </p>
      )}
      {ad && (
        <button type="button" className="btn small skip-ad" onClick={() => player.seek(ad.end)}>
          Skip ad
        </button>
      )}
      <Scrubber
        time={time}
        duration={duration}
        chapters={chapters}
        ads={ads}
        onSeek={player.seek}
      />
      <div className="controls-row">
        <button
          type="button"
          className="control"
          aria-label={`Skip back ${SKIP_BACK_S} seconds`}
          onClick={() => player.skip(-SKIP_BACK_S)}
        >
          <SkipIcon back />
          <span className="control-num">{SKIP_BACK_S}</span>
        </button>
        <button
          type="button"
          className="control play"
          aria-label={playing ? 'Pause' : 'Play'}
          onClick={player.toggle}
        >
          {playing ? <PauseIcon /> : <PlayIcon />}
        </button>
        <button
          type="button"
          className="control"
          aria-label={`Skip forward ${SKIP_FORWARD_S} seconds`}
          onClick={() => player.skip(SKIP_FORWARD_S)}
        >
          <SkipIcon />
          <span className="control-num">{SKIP_FORWARD_S}</span>
        </button>
        <button
          type="button"
          className="control text"
          aria-label={`Speed ${formatSpeed(speed)}`}
          onClick={() => setSheet('speed')}
        >
          {formatSpeed(speed)}
        </button>
        <button
          type="button"
          className={sleep ? 'control text on' : 'control text'}
          aria-label={sleep ? `Sleep timer: ${sleepLabel(sleep)}` : 'Sleep timer'}
          onClick={() => setSheet('sleep')}
        >
          {sleep ? sleepLabel(sleep) : <MoonIcon />}
        </button>
      </div>
      {sheet === 'speed' && <SpeedSheet player={player} onClose={() => setSheet(null)} />}
      {sheet === 'sleep' && <SleepSheet player={player} onClose={() => setSheet(null)} />}
    </div>
  )
}

/** The ad playing at `t`, if one is. Never skipped by itself (design.md §6.1). */
function adAt(ads: Ad[], t: number): Ad | undefined {
  return ads.find((a) => a.start <= t && t < a.end)
}

/** Where playback is: drag to move it. Chapter starts are ticks, ads are hatched (docs/ui.md
 * §4.1). */
function Scrubber({
  time,
  duration,
  chapters,
  ads,
  onSeek,
}: {
  time: number
  duration: number
  chapters: Chapter[]
  ads: Ad[]
  onSeek: (t: number) => void
}) {
  // While dragging, the bubble and times follow the finger; playback moves on release.
  const [drag, setDrag] = useState<number | null>(null)
  const shown = drag ?? time
  const max = Math.max(duration, 1)
  const chapter = chapters.findLast((c) => c.start <= shown)
  const fraction = Math.min(shown / max, 1)
  const commit = () => {
    if (drag !== null) onSeek(drag)
    setDrag(null)
  }

  return (
    <div className="scrubber">
      <div className="scrubber-track" style={{ '--at': fraction } as React.CSSProperties}>
        {ads
          .filter((a) => a.start < max)
          .map((a) => (
            <span
              key={a.id}
              className="scrubber-ad"
              style={{
                left: `${(a.start / max) * 100}%`,
                width: `${((Math.min(a.end, max) - a.start) / max) * 100}%`,
              }}
            />
          ))}
        {chapters
          .filter((c) => c.start > 0 && c.start < max)
          .map((c) => (
            <span
              key={c.start}
              className="scrubber-tick"
              style={{ left: `${(c.start / max) * 100}%` }}
            />
          ))}
        <span className="scrubber-head" />
      </div>
      <input
        type="range"
        aria-label="Playback position"
        aria-valuetext={`${formatClock(shown)} of ${formatClock(duration)}`}
        min={0}
        max={max}
        step={1}
        value={Math.min(shown, max)}
        onChange={(e) => setDrag(Number(e.target.value))}
        onPointerUp={commit}
        onKeyUp={commit}
        onBlur={commit}
      />
      {drag !== null && (
        <span className="scrubber-bubble" style={{ left: `${fraction * 100}%` }}>
          {formatClock(drag)}
          {chapter?.title ? ` · ${chapter.title}` : ''}
        </span>
      )}
      <div className="scrubber-times">
        <span>{formatClock(shown)}</span>
        <span>−{formatClock(Math.max(duration - shown, 0))}</span>
      </div>
    </div>
  )
}

function SpeedSheet({ player, onClose }: { player: Player; onClose: () => void }) {
  const client = useQueryClient()
  const toast = useToast()
  const episode = player.episode
  const show = episode?.feed_title ?? 'this show'
  const useForShow = useMutation({
    mutationFn: (speed: number) => api.updateFeed(episode?.feed_id ?? 0, { default_speed: speed }),
    onSuccess: async () => {
      toast(`${formatSpeed(player.speed)} for every episode of ${show}`)
      if (episode) await client.invalidateQueries(queries.episode(episode.id))
    },
  })

  return (
    <Sheet title="Speed" onClose={onClose}>
      <div className="speed">
        <output className="speed-value" htmlFor="speed-slider">
          {formatSpeed(player.speed)}
        </output>
        <input
          id="speed-slider"
          type="range"
          aria-label="Playback speed"
          min={MIN_SPEED}
          max={MAX_SPEED}
          step={0.1}
          value={player.speed}
          onChange={(e) => player.setSpeed(Number(e.target.value))}
        />
        <div className="speed-ends" aria-hidden>
          <span>{formatSpeed(MIN_SPEED)}</span>
          <span>{formatSpeed(MAX_SPEED)}</span>
        </div>
        <button
          type="button"
          className="btn"
          disabled={!episode || useForShow.isPending}
          onClick={() => useForShow.mutate(player.speed)}
        >
          Use for all episodes of {show}
        </button>
      </div>
    </Sheet>
  )
}

const SLEEP_MINUTES = [5, 15, 30, 45, 60]

function SleepSheet({ player, onClose }: { player: Player; onClose: () => void }) {
  const choose = (sleep: Sleep | null) => {
    player.setSleep(sleep)
    onClose()
  }
  return (
    <Sheet title="Sleep timer" onClose={onClose}>
      <div className="sleep-options">
        {SLEEP_MINUTES.map((m) => (
          <button
            key={m}
            type="button"
            className="btn"
            onClick={() => choose({ kind: 'timer', endsAt: Date.now() + m * 60_000 })}
          >
            {m} min
          </button>
        ))}
        <button type="button" className="btn" onClick={() => choose({ kind: 'episode' })}>
          End of episode
        </button>
        {player.sleep && (
          <button type="button" className="btn quiet" onClick={() => choose(null)}>
            Turn off
          </button>
        )}
      </div>
    </Sheet>
  )
}

function sleepLabel(sleep: Sleep): string {
  if (sleep.kind === 'episode') return 'End'
  const minutes = Math.max(1, Math.ceil((sleep.endsAt - Date.now()) / 60_000))
  return `${minutes} min`
}

export function PlayIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden>
      <path d="M7 4.5v15l12.5-7.5z" fill="currentColor" />
    </svg>
  )
}

export function PauseIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden>
      <path d="M6.5 4.5h4v15h-4zm7 0h4v15h-4z" fill="currentColor" />
    </svg>
  )
}

function SkipIcon({ back = false }: { back?: boolean }) {
  return (
    <svg viewBox="0 0 24 24" aria-hidden style={back ? undefined : { transform: 'scaleX(-1)' }}>
      <path
        d="M12 4a8 8 0 1 1-7.4 5"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
      />
      <path
        d="M4 3.5v5.5h5.5"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  )
}

function MoonIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden>
      <path
        d="M19.5 14.5A8 8 0 0 1 9.5 4.5a8 8 0 1 0 10 10z"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinejoin="round"
      />
    </svg>
  )
}
