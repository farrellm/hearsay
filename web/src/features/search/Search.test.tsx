import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import type { SearchEpisode, SearchResults } from '@/api/client'
import { GRIDLOCK, transcribedDetail, TRANSCRIPT } from '@/test/fixtures'
import { audio, metadataLoaded } from '@/test/media'
import { mockApi } from '@/test/mockApi'
import { renderApp } from '@/test/render'

const BATTERIES: SearchEpisode = {
  id: 3,
  feed_id: 1,
  feed_title: 'Gridlock',
  title: 'The battery problem nobody budgets for',
  published_at: '2026-10-28T09:00:00+00:00',
  duration_s: 4320,
  artwork: null,
  moments: [
    {
      start: 9,
      end: 11,
      speaker: { label: 'S1', name: 'Marcus', guessed: true },
      snippet: [
        { text: "It can't, not without ", hit: false },
        { text: 'storage', hit: true },
        { text: '.', hit: false },
      ],
    },
    {
      start: 65,
      end: 69,
      speaker: { label: 'S0', name: null, guessed: true },
      snippet: [
        { text: 'Right, and the ', hit: false },
        { text: 'storage', hit: true },
        { text: ' gets cheaper every year.', hit: false },
      ],
    },
  ],
}

const MARGINS: SearchEpisode = {
  ...BATTERIES,
  id: 7,
  feed_id: 2,
  feed_title: 'Long Division',
  title: 'Margins of error, part 2',
  moments: [{ start: 3723, end: 3725, speaker: null, snippet: [{ text: 'storage', hit: true }] }],
}

function results(changes: Partial<SearchResults> = {}): SearchResults {
  return {
    query: 'storage',
    order: 'best',
    episodes: [BATTERIES, MARGINS],
    more: false,
    ...changes,
  }
}

/** The app on the Search tab, answering searches with `answer`. */
async function openSearch(answer: (q: string, limit: number) => SearchResults = () => results()) {
  const searches: { q: string; limit: number }[] = []
  const fetchMock = mockApi({
    'GET /api/feeds': () => [GRIDLOCK],
    'GET /api/search': () => {
      const input = fetchMock.mock.lastCall?.[0] ?? ''
      const href = input instanceof Request ? input.url : input.toString()
      const url = new URL(href, 'http://localhost')
      const q = url.searchParams.get('q') ?? ''
      const limit = Number(url.searchParams.get('limit'))
      searches.push({ q, limit })
      return answer(q, limit)
    },
    'GET /api/episodes/3': () => transcribedDetail(3, { state: 'indexed' }),
    'GET /api/episodes/3/transcript': () => TRANSCRIPT,
  })
  renderApp()
  await userEvent.click(screen.getByRole('button', { name: 'Search' }))
  return { searches, box: screen.getByRole('searchbox', { name: 'Search every transcript' }) }
}

function result(title: string) {
  const heading = screen.getByText(title)
  const item = heading.closest('li')
  if (!item) throw new Error(`no result ${title}`)
  return within(item)
}

describe('Search', () => {
  it('finds moments across episodes, grouped by episode', async () => {
    const { searches, box } = await openSearch()
    expect(box).toHaveFocus()
    await userEvent.type(box, 'storage')

    const marcus = await screen.findByRole('button', {
      name: "Marcus, 0:09: It can't, not without storage.",
    })
    // Typing settles before it searches: one request for the whole word.
    expect(searches).toEqual([{ q: 'storage', limit: 20 }])
    // A guessed name looks like a guess; the match is underlined, not marked.
    expect(within(marcus).getByText('Marcus?')).toHaveClass('guessed')
    expect(within(marcus).getByText('storage')).toHaveClass('hit')
    const batteries = result('The battery problem nobody budgets for')
    expect(batteries.getByText('Gridlock')).toBeInTheDocument()
    expect(batteries.getByText('Oct 28')).toBeInTheDocument()
    expect(
      batteries.getByRole('button', {
        name: 'Speaker 1, 1:05: Right, and the storage gets cheaper every year.',
      }),
    ).toBeInTheDocument()
    // No speakers: just the time.
    expect(
      result('Margins of error, part 2').getByRole('button', { name: '1:02:03: storage' }),
    ).toBeInTheDocument()
  })

  it('opens a moment paused at its time, and keeps the search for coming back', async () => {
    const { box } = await openSearch()
    await userEvent.type(box, 'storage')
    await userEvent.click(await screen.findByRole('button', { name: /^Marcus, 0:09/ }))

    expect(window.location.pathname + window.location.search).toBe('/e/3?t=9')
    expect(await screen.findByText(/✓ Searchable/)).toBeInTheDocument()
    // Nothing was playing: loaded there, paused. Browsing results never starts the audio.
    await waitFor(() => expect(audio().getAttribute('src')).toBe('/api/audio/3'))
    metadataLoaded(4320)
    expect(audio().currentTime).toBe(9)
    expect(audio().paused).toBe(true)

    await userEvent.click(screen.getByRole('button', { name: '‹ Back' }))
    expect(screen.getByRole('searchbox')).toHaveValue('storage')
    expect(screen.getByRole('button', { name: /^Marcus, 0:09/ })).toBeInTheDocument()

    // The search is remembered: clearing the box lists it.
    await userEvent.clear(screen.getByRole('searchbox'))
    const recent = within(await screen.findByRole('region', { name: 'Recent searches' }))
    await userEvent.click(recent.getByRole('button', { name: 'storage' }))
    expect(screen.getByRole('searchbox')).toHaveValue('storage')
  })

  it('says when nothing matched', async () => {
    const { box } = await openSearch((q) => results({ query: q, episodes: [] }))
    await userEvent.type(box, 'grid storag')
    expect(await screen.findByText('Nothing matched “grid storag”.')).toBeInTheDocument()
  })

  it('says when common words put the newest first', async () => {
    const { box } = await openSearch((q) => results({ query: q, order: 'newest' }))
    await userEvent.type(box, 'the so')
    expect(await screen.findByText(/so the newest come first/)).toBeInTheDocument()
  })

  it('loads more episodes', async () => {
    const { searches, box } = await openSearch((q, limit) =>
      results({
        query: q,
        more: limit < 40,
        episodes: limit < 40 ? [BATTERIES] : [BATTERIES, MARGINS],
      }),
    )
    await userEvent.type(box, 'storage')
    await userEvent.click(await screen.findByRole('button', { name: 'More episodes' }))
    expect(await screen.findByText('Margins of error, part 2')).toBeInTheDocument()
    expect(searches.at(-1)).toEqual({ q: 'storage', limit: 40 })
    expect(screen.queryByRole('button', { name: 'More episodes' })).toBeNull()
  })
})
