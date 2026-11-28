import './player.css'

import { Artwork } from '@/components/Artwork'

import { usePlayer } from './context'
import { PauseIcon, PlayIcon } from './Controls'

/** The loaded episode, above the tab bar on every screen (docs/ui.md §3). Tapping it opens
 * the episode screen, which is the player. */
export function MiniPlayer({ onOpen }: { onOpen: (id: number) => void }) {
  const { episode, playing, time, duration, toggle } = usePlayer()
  if (!episode) return null
  const fraction = duration > 0 ? Math.min(time / duration, 1) : 0

  return (
    <div className="mini-player">
      <span className="mini-progress" style={{ transform: `scaleX(${fraction})` }} aria-hidden />
      <button type="button" className="mini-open" onClick={() => onOpen(episode.id)}>
        <Artwork sha={episode.artwork} size={48} />
        <span className="row-text">
          <span className="mini-title">{episode.title ?? 'Untitled episode'}</span>
          {episode.feed_title && <span className="row-note">{episode.feed_title}</span>}
        </span>
      </button>
      <button
        type="button"
        className="control play small"
        aria-label={playing ? 'Pause' : 'Play'}
        onClick={toggle}
      >
        {playing ? <PauseIcon /> : <PlayIcon />}
      </button>
    </div>
  )
}
