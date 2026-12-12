import type { EpisodeDetail } from '@/api/client'
import { momentUrl } from '@/app/route'
import { Sheet } from '@/components/Sheet'
import { useToast } from '@/components/toast'
import { formatClock } from '@/lib/format'

import type { Row } from './model'

/** A segment's actions (docs/ui.md §4.1): copy it, copy a link to its moment, share, or
 * rename its speaker. */
export function SegmentSheet({
  episode,
  row,
  speaker,
  onRename,
  onClose,
}: {
  episode: EpisodeDetail
  row: Row
  speaker: { name: string; guessed: boolean } | undefined
  onRename: () => void
  onClose: () => void
}) {
  const toast = useToast()
  const url = new URL(momentUrl(episode.id, row.start), window.location.origin).href
  const title = episode.title ?? 'Untitled episode'
  const canShare = typeof navigator.share === 'function'

  const copy = (text: string, done: string) => {
    onClose()
    navigator.clipboard
      .writeText(text)
      .then(() => toast(done))
      .catch(() => toast("Couldn't copy. Select the text and copy it instead."))
  }

  return (
    <Sheet
      title={`${speaker ? `${speaker.name}${speaker.guessed ? '?' : ''}, ` : ''}${formatClock(row.start)}`}
      onClose={onClose}
    >
      <blockquote className="segment-quote">{row.text}</blockquote>
      <div className="sheet-actions">
        <button type="button" className="btn" onClick={() => copy(row.text, 'Text copied')}>
          Copy text
        </button>
        <button type="button" className="btn" onClick={() => copy(url, 'Link copied')}>
          Copy link to this moment
        </button>
        {speaker && (
          <button type="button" className="btn" onClick={onRename}>
            Rename {speaker.name}
            {speaker.guessed && '?'}
          </button>
        )}
        {canShare && (
          <button
            type="button"
            className="btn"
            onClick={() => {
              onClose()
              navigator.share({ title, text: `“${row.text}”`, url }).catch(() => {
                // Dismissed: nothing to say.
              })
            }}
          >
            Share
          </button>
        )}
      </div>
    </Sheet>
  )
}
