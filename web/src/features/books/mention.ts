import type {
  BookSummary,
  EntityKind,
  MediaType,
  Mention,
  MentionKind,
  PersonRole,
  Speaker,
} from '@/api/client'
import { speakerName } from '@/features/transcript/model'

type BookMentionData = Extract<Mention, { kind: 'book' }>['data']

/** How a mention's speaker felt about the book, as its line says it. */
const HOW: Record<BookMentionData['sentiment'], string> = {
  recommends: 'Recommended',
  mentions: 'Mentioned',
  criticizes: 'Criticized',
}

/** Who brought a book up, and how: "Recommended by Marcus?", "Mentioned by Frank". The
 * speaker is named as the episode names them (`speakers`), a guess ending in "?". */
export function howMentioned(data: BookMentionData, speakers: Speaker[]): string {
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

/** What each type of film is called: singular, and plural for a count. */
const MEDIA_TYPE: Record<MediaType, [string, string]> = {
  film: ['Film', 'films'],
  show: ['Show', 'shows'],
  podcast: ['Podcast', 'podcasts'],
  article: ['Article', 'articles'],
  paper: ['Paper', 'papers'],
}

/** A film's type and creator, for under its title: "Film, Ken Burns", "Article". */
export function mediaNote(type: MediaType | null, creator: string | null): string | null {
  const parts = [type && MEDIA_TYPE[type][0], creator].filter(Boolean)
  return parts.length > 0 ? parts.join(', ') : null
}

/** How a person comes up in a mention. */
export const ROLE: Record<PersonRole, string> = {
  host: 'Host',
  guest: 'Guest',
  mentioned: 'Mentioned',
}

/** A role as a show's feed credits it ("guest", "producer"), capitalized. */
export function creditRole(role: string | null): string {
  if (!role) return 'Credited'
  return role.charAt(0).toUpperCase() + role.slice(1)
}

/** Who brought a film up: "Mentioned by Marcus?", or "Mentioned". */
export function whoMentioned(
  data: { speaker: string | null; mentioned_by: string | null },
  speakers: Speaker[],
): string {
  if (data.speaker !== null) {
    const { name, guessed } = speakerName(data.speaker, speakers)
    return `Mentioned by ${name}${guessed ? '?' : ''}`
  }
  return data.mentioned_by ? `Mentioned by ${data.mentioned_by}` : 'Mentioned'
}

/** How often a film or a person comes up, for its row (docs/ui.md §4.4): "Mentioned in 2
 * episodes", "Guest in 1 episode, mentioned in 3", "Host in 40 episodes". */
export function howOftenNamed(
  entity: Pick<BookSummary, 'episodes' | 'guest' | 'host'>,
  kind: EntityKind,
): string {
  if (kind !== 'person') return `Mentioned in ${episodes(entity.episodes)}`
  const roles = [
    entity.host > 0 && `host in ${episodes(entity.host)}`,
    entity.guest > 0 && `guest in ${episodes(entity.guest)}`,
  ].filter((r): r is string => typeof r === 'string')
  if (roles.length === 0) return `Mentioned in ${episodes(entity.episodes)}`
  const rest = entity.episodes - entity.host - entity.guest
  const text = rest > 0 ? [...roles, `mentioned in ${rest}`].join(', ') : roles.join(', ')
  return text.charAt(0).toUpperCase() + text.slice(1)
}

/** A mention as the episode screen lists it: what it's of, and the lines under that. */
export function mentionText(m: Mention, speakers: Speaker[]): { title: string; notes: string[] } {
  switch (m.kind) {
    case 'book':
      return {
        title: m.data.title,
        notes: [m.data.author, howMentioned(m.data, speakers)].filter(isText),
      }
    case 'media':
      return {
        title: m.data.title,
        notes: [mediaNote(m.data.type, m.data.creator), whoMentioned(m.data, speakers)].filter(
          isText,
        ),
      }
    case 'person':
      return { title: m.data.name, notes: [ROLE[m.data.role]] }
    case 'link':
      return {
        title: m.data.url ?? m.data.name ?? '',
        notes: [m.data.url ? m.data.name : null, m.data.code && `Code ${m.data.code}`].filter(
          isText,
        ),
      }
  }
}

function isText(s: string | null | undefined): s is string {
  return typeof s === 'string' && s !== ''
}

function joinAnd(words: string[]): string {
  const last = words.at(-1)
  if (last === undefined || words.length === 1) return words.join('')
  return `${words.slice(0, -1).join(', ')} and ${last}`
}

/** The one line a kind's mentions collapse to on the episode screen (docs/ui.md §4.1): "4
 * books mentioned", "3 films and shows mentioned", "2 people named", "1 link". */
export function mentionCount(kind: MentionKind, mentions: Mention[]): string {
  const n = mentions.length
  switch (kind) {
    case 'book':
      return n === 1 ? '1 book mentioned' : `${n} books mentioned`
    case 'media': {
      const types = (Object.keys(MEDIA_TYPE) as MediaType[]).filter((t) =>
        mentions.some((m) => m.kind === 'media' && m.data.type === t),
      )
      if (n === 1 && types[0]) return `1 ${MEDIA_TYPE[types[0]][0].toLowerCase()} mentioned`
      return `${n} ${joinAnd(types.map((t) => MEDIA_TYPE[t][1]))} mentioned`
    }
    case 'person':
      return n === 1 ? '1 person named' : `${n} people named`
    case 'link':
      return n === 1 ? '1 link' : `${n} links`
  }
}

/** The segments of the Books tab, in order. */
export const ENTITY_KINDS: EntityKind[] = ['book', 'media', 'person']

/** Each segment's name, and what it says while it has nothing to list. */
export const SEGMENTS: Record<EntityKind, { label: string; empty: [string, string] }> = {
  book: {
    label: 'Books',
    empty: ['No books yet', 'Books mentioned in episodes will be listed here.'],
  },
  media: {
    label: 'Media',
    empty: [
      'No films or shows yet',
      'Films, shows, podcasts, articles and papers mentioned in episodes will be listed here.',
    ],
  },
  person: {
    label: 'People',
    empty: ['No people yet', 'Hosts, guests and the people talked about will be listed here.'],
  },
}
