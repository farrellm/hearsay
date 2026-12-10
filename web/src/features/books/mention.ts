import type { BookSummary, Mention, Speaker } from '@/api/client'
import { speakerName } from '@/features/transcript/model'

/** How a mention's speaker felt about the book, as its line says it. */
const HOW: Record<Mention['data']['sentiment'], string> = {
  recommends: 'Recommended',
  mentions: 'Mentioned',
  criticizes: 'Criticized',
}

/** Who brought a book up, and how: "Recommended by Marcus?", "Mentioned by Frank". The
 * speaker is named as the episode names them (`speakers`), a guess ending in "?". */
export function howMentioned(data: Mention['data'], speakers: Speaker[]): string {
  if (data.speaker !== null) {
    const { name, guessed } = speakerName(data.speaker, speakers)
    return `${HOW[data.sentiment]} by ${name}${guessed ? '?' : ''}`
  }
  if (data.recommended_by) return `${HOW[data.sentiment]} by ${data.recommended_by}`
  return HOW[data.sentiment]
}

function episodes(n: number): string {
  return n === 1 ? '1 episode' : `${n} episodes`
}

/** How often a book comes up, for its row in the Books tab (docs/ui.md §4.4). */
export function howOften(book: Pick<BookSummary, 'episodes' | 'recommended'>): string {
  if (book.recommended === book.episodes) return `Recommended in ${episodes(book.episodes)}`
  if (book.recommended === 0) return `Mentioned in ${episodes(book.episodes)}`
  return `Mentioned in ${episodes(book.episodes)}, recommended in ${book.recommended}`
}

/** A work's title without its subtitle, as a toast names it. */
export function shortTitle(title: string): string {
  const short = title.split(':', 1)[0]?.trim() ?? ''
  return short === '' ? title : short
}
