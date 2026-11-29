// The episode screen's URL: `/e/<id>`, with `?t=<seconds>` for a moment (design.md §9.1).

export interface EpisodeRoute {
  id: number
  t?: number
}

export function episodeFromUrl(location: {
  pathname: string
  search: string
}): EpisodeRoute | null {
  const match = /^\/e\/(\d+)\/?$/.exec(location.pathname)
  if (!match) return null
  const id = Number(match[1])
  const t = Number.parseFloat(new URLSearchParams(location.search).get('t') ?? '')
  return Number.isFinite(t) && t >= 0 ? { id, t } : { id }
}

export function episodeUrl(id: number): string {
  return `/e/${id}`
}

/** A link to a moment of an episode, to a tenth of a second (never after the moment). */
export function momentUrl(id: number, seconds: number): string {
  const t = Math.max(0, Math.floor(seconds * 10) / 10)
  return `${episodeUrl(id)}?t=${t}`
}
