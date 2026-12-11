import type { BookMentionRow } from '@/api/client'
import { Artwork } from '@/components/Artwork'
import { formatClock, formatDate } from '@/lib/format'

type Episode = Pick<BookMentionRow, 'episode_title' | 'feed_title' | 'published_at' | 'artwork'>

/** The episode a mention is in: its artwork, show and date, and title. */
function MentionEpisode({ episode: e }: { episode: Episode }) {
  return (
    <span className="mention-episode">
      <Artwork sha={e.artwork} size={48} />
      <span className="row-text">
        <span className="row-note">
          {[e.feed_title, e.published_at && formatDate(e.published_at)].filter(Boolean).join(', ')}
        </span>
        <span className="episode-title">{e.episode_title ?? 'Untitled episode'}</span>
      </span>
    </span>
  )
}

/** A mention on a book's (film's, person's) page: its episode, its time, who brought it up
 * and how (`who`), and the quote. It opens its moment, as a search result does. */
export function MentionRow({
  mention: m,
  who,
  onOpen,
}: {
  mention: Episode & Pick<BookMentionRow, 't' | 'quote'>
  who: string
  onOpen: () => void
}) {
  const clock = formatClock(m.t)
  return (
    <button
      type="button"
      className="mention-open"
      aria-label={`${m.episode_title ?? 'Untitled episode'}, ${clock}: ${who}. ${m.quote}`}
      onClick={onOpen}
    >
      <MentionEpisode episode={m} />
      <span className="mention-line">
        <span className="stamp">{clock}</span>
        <span className="row-note">{who}</span>
      </span>
      <q>{m.quote}</q>
    </button>
  )
}

/** An episode a show's feed credits a person on: no moment, so it opens the episode. */
export function CreditRow({
  episode,
  role,
  onOpen,
}: {
  episode: Episode
  role: string
  onOpen: () => void
}) {
  return (
    <button
      type="button"
      className="mention-open"
      aria-label={`${episode.episode_title ?? 'Untitled episode'}: ${role}`}
      onClick={onOpen}
    >
      <MentionEpisode episode={episode} />
      <span className="mention-line">
        <span className="row-note">{role}</span>
      </span>
    </button>
  )
}
