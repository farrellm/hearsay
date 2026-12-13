import { useQuery } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'

import type { BookSort, EntityKind } from '@/api/client'
import { queries } from '@/api/queries'
import { ToastProvider } from '@/components/Toast'
import { BookScreen } from '@/features/books/BookScreen'
import { BooksScreen } from '@/features/books/BooksScreen'
import { EntityScreen } from '@/features/books/EntityScreen'
import { SEGMENTS } from '@/features/books/mention'
import { LibraryScreen } from '@/features/library/LibraryScreen'
import { SettingsScreen } from '@/features/library/SettingsScreen'
import { ShowScreen } from '@/features/library/ShowScreen'
import { usePlayer } from '@/features/player/context'
import { Controls } from '@/features/player/Controls'
import { EpisodeScreen } from '@/features/player/EpisodeScreen'
import { MiniPlayer } from '@/features/player/MiniPlayer'
import { PlayerProvider } from '@/features/player/PlayerProvider'
import { DEFAULT_OPTIONS, type SearchOptions } from '@/features/search/options'
import { SearchScreen } from '@/features/search/SearchScreen'
import { GpuChip } from '@/features/session/SessionSheet'
import { UpNextScreen } from '@/features/upnext/UpNextScreen'
import { useHeightVar } from '@/hooks/useHeightVar'

import { episodeFromUrl, type EpisodeRoute, episodeUrl, momentUrl } from './route'
import { type Tab, TABS } from './tabs'
import { useServerEvents } from './useServerEvents'

/** Where the Library tab is: the list of shows, one show, or settings. */
type LibraryView = { kind: 'shows' } | { kind: 'show'; id: number } | { kind: 'settings' }

/** Where the Books tab is: the list (of books, films or people), or one of them. */
type BooksView = { kind: 'list' } | { kind: 'book'; id: number } | { kind: 'entity'; id: number }

/** The app shell (docs/ui.md §3): header, the current tab's screen, the player and the tab
 * bar. */
export function App() {
  return (
    <ToastProvider>
      <PlayerProvider>
        <Shell />
      </PlayerProvider>
    </ToastProvider>
  )
}

function Shell() {
  const [tab, setTab] = useState<Tab>('Library')
  const [library, setLibrary] = useState<LibraryView>({ kind: 'shows' })
  const [books, setBooks] = useState<BooksView>({ kind: 'list' })
  const [bookSort, setBookSort] = useState<BookSort>('recent')
  const [segment, setSegment] = useState<EntityKind>('book')
  // Kept here, not in the Search tab, so a search is still there when you come back to it.
  const [query, setQuery] = useState('')
  const [searchOptions, setSearchOptions] = useState<SearchOptions>(DEFAULT_OPTIONS)
  const { episode, openEpisode, closeEpisode } = useEpisodeRoute()
  const player = usePlayer()
  const health = useQuery(queries.health())
  useServerEvents()
  useNotificationTaps((url) => {
    const target = episodeFromUrl(new URL(url, window.location.origin))
    if (target) {
      openEpisode(target.id, target.t)
      return
    }
    // Anything else ("5 new episodes", the budget, a show failing) opens the Library.
    if (episode) closeEpisode()
    setTab('Library')
    setLibrary({ kind: 'shows' })
  })
  const toShows = () => setLibrary({ kind: 'shows' })
  const toBooks = () => setBooks({ kind: 'list' })
  const nestedBook = tab === 'Books' && books.kind !== 'list'
  const nested = (tab === 'Library' && library.kind !== 'shows') || nestedBook
  const playerOpen = episode !== null && player.episode?.id === episode.id
  const headerRef = useRef<HTMLElement>(null)
  const dockRef = useRef<HTMLDivElement>(null)
  useHeightVar(headerRef, '--header-h')
  useHeightVar(dockRef, '--dock-h')

  return (
    <div className="app">
      <header ref={headerRef} className="app-header">
        {episode ? (
          <button type="button" className="back" onClick={closeEpisode}>
            ‹ {nested || tab !== 'Library' ? 'Back' : 'Library'}
          </button>
        ) : nested ? (
          <button type="button" className="back" onClick={nestedBook ? toBooks : toShows}>
            ‹ {nestedBook ? SEGMENTS[segment].label : 'Library'}
          </button>
        ) : (
          <h1>{tab}</h1>
        )}
        {!episode && nested && library.kind === 'settings' && (
          <h1 className="nested-title">Settings</h1>
        )}
        {!episode && (
          <div className="header-actions">
            {tab === 'Library' && library.kind === 'shows' && (
              <button
                type="button"
                className="btn quiet"
                onClick={() => setLibrary({ kind: 'settings' })}
              >
                Settings
              </button>
            )}
            <GpuChip />
          </div>
        )}
      </header>
      {health.isError && (
        <p className="server-down" role="alert">
          Couldn't reach the server. Check that Tailscale is connected.
        </p>
      )}
      <main className="app-main">
        {episode ? (
          <EpisodeScreen key={episode.id} id={episode.id} at={episode.t} />
        ) : tab === 'Library' ? (
          <Library
            view={library}
            onOpenShow={(id) => setLibrary({ kind: 'show', id })}
            onOpenEpisode={openEpisode}
            onBack={toShows}
          />
        ) : tab === 'Books' ? (
          books.kind === 'book' ? (
            <BookScreen
              key={books.id}
              id={books.id}
              onOpenBook={(id) => setBooks({ kind: 'book', id })}
              onOpenMoment={openEpisode}
            />
          ) : books.kind === 'entity' ? (
            <EntityScreen key={books.id} id={books.id} onOpenMoment={openEpisode} />
          ) : (
            <BooksScreen
              kind={segment}
              onKind={setSegment}
              sort={bookSort}
              onSort={setBookSort}
              onOpen={(id) => setBooks({ kind: segment === 'book' ? 'book' : 'entity', id })}
            />
          )
        ) : (
          <Screen
            tab={tab}
            search={{
              query,
              onQuery: setQuery,
              options: searchOptions,
              onOptions: setSearchOptions,
            }}
            onOpenEpisode={openEpisode}
          />
        )}
      </main>
      <div ref={dockRef} className="dock">
        {playerOpen ? <Controls /> : <MiniPlayer onOpen={openEpisode} />}
        <nav className="tab-bar" aria-label="Tabs">
          {TABS.map((t) => (
            <button
              key={t}
              type="button"
              aria-current={t === tab && !episode ? 'page' : undefined}
              onClick={() => {
                // Over an episode, the tab you're on closes it, back to where you were; any
                // other time, Library and Books go back to their lists.
                const back = episode !== null && t === tab
                if (episode) closeEpisode()
                if (t === 'Library' && !back) toShows()
                if (t === 'Books' && !back) toBooks()
                setTab(t)
              }}
            >
              {t}
            </button>
          ))}
        </nav>
      </div>
    </div>
  )
}

/** A notification tapped while the app is open: the service worker posts where it goes. A
 * cold start opens that URL instead. */
function useNotificationTaps(open: (url: string) => void) {
  const latest = useRef(open)
  useEffect(() => {
    latest.current = open
  })
  useEffect(() => {
    if (!('serviceWorker' in navigator)) return
    const sw = navigator.serviceWorker
    const onMessage = (e: MessageEvent<{ type?: string; url?: string } | null>) => {
      if (e.data?.type === 'open' && e.data.url) latest.current(e.data.url)
    }
    sw.addEventListener('message', onMessage)
    return () => sw.removeEventListener('message', onMessage)
  }, [])
}

/**
 * The episode screen sits on top of any tab, and has a URL (`/e/12?t=30`) so a link to a
 * moment opens it from a cold start. Opening it pushes a history entry, so the browser's Back
 * closes it too.
 */
function useEpisodeRoute() {
  const [episode, setEpisode] = useState<EpisodeRoute | null>(() => episodeFromUrl(window.location))

  useEffect(() => {
    const onPop = () => setEpisode(episodeFromUrl(window.location))
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [])

  /** Open an episode, or with `t`, a moment of it (a search result). */
  const openEpisode = useCallback((id: number, t?: number) => {
    window.history.pushState(
      { episode: id },
      '',
      t === undefined ? episodeUrl(id) : momentUrl(id, t),
    )
    setEpisode(t === undefined ? { id } : { id, t })
  }, [])

  const closeEpisode = useCallback(() => {
    // Ours to pop if this app pushed it; a cold-started link has nothing behind it.
    if ((window.history.state as { episode?: number } | null)?.episode !== undefined)
      window.history.back()
    else window.history.replaceState(null, '', '/')
    setEpisode(null)
  }, [])

  return { episode, openEpisode, closeEpisode }
}

function Library({
  view,
  onOpenShow,
  onOpenEpisode,
  onBack,
}: {
  view: LibraryView
  onOpenShow: (id: number) => void
  onOpenEpisode: (id: number) => void
  onBack: () => void
}) {
  switch (view.kind) {
    case 'shows':
      return <LibraryScreen onOpenShow={onOpenShow} />
    case 'show':
      return <ShowScreen key={view.id} id={view.id} onGone={onBack} onOpenEpisode={onOpenEpisode} />
    case 'settings':
      return <SettingsScreen />
  }
}

function Screen({
  tab,
  search,
  onOpenEpisode,
}: {
  tab: Exclude<Tab, 'Library' | 'Books'>
  search: {
    query: string
    onQuery: (q: string) => void
    options: SearchOptions
    onOptions: (options: SearchOptions) => void
  }
  onOpenEpisode: (id: number, t?: number) => void
}) {
  switch (tab) {
    case 'Search':
      return <SearchScreen {...search} onOpenMoment={onOpenEpisode} />
    case 'Up Next':
      return <UpNextScreen onOpenEpisode={onOpenEpisode} />
  }
}
