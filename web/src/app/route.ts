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
