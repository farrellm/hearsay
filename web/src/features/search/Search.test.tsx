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

const LONG_DIVISION = { ...GRIDLOCK, id: 2, title: 'Long Division' }

/** The app on the Search tab, answering searches with `answer`. Each search's query string is
 * kept in `params`, and `searches` has its query and page size. */
async function openSearch(
  answer: (q: string, limit: number, params: Record<string, string>) => SearchResults = () =>
    results(),
  speakers: string[] = [],
) {
  const searches: { q: string; limit: number }[] = []
  const params: Record<string, string>[] = []
  const fetchMock = mockApi({
    'GET /api/feeds': () => [GRIDLOCK, LONG_DIVISION],
    'GET /api/speakers': () => speakers,
    'GET /api/search': () => {
      const input = fetchMock.mock.lastCall?.[0] ?? ''
      const href = input instanceof Request ? input.url : input.toString()
      const url = new URL(href, 'http://localhost')
      const q = url.searchParams.get('q') ?? ''
      const limit = Number(url.searchParams.get('limit'))
      searches.push({ q, limit })
      params.push(Object.fromEntries(url.searchParams))
      return answer(q, limit, Object.fromEntries(url.searchParams))
    },
    'GET /api/episodes/3': () => transcribedDetail(3, { state: 'indexed' }),
    'GET /api/episodes/3/transcript': () => TRANSCRIPT,
  })
  renderApp()
  await userEvent.click(screen.getByRole('button', { name: 'Search' }))
  return {
    searches,
    params,
    box: screen.getByRole('searchbox', { name: 'Search every transcript' }),
  }
}

function result(title: string) {
  const heading = screen.getByText(title)
  const item = heading.closest('li')
  if (!item) throw new Error(`no result ${title}`)
  return within(item)
}

describe('Search', () => {
  it('finds moments across episodes, grouped by episode', async () => {
    const { searches, params, box } = await openSearch()
    expect(box).toHaveFocus()
    await userEvent.type(box, 'storage')

    const marcus = await screen.findByRole('button', {
      name: "Marcus, 0:09: It can't, not without storage.",
    })
    // Typing settles before it searches: one request for the whole word, by words and meaning.
    expect(searches).toEqual([{ q: 'storage', limit: 20 }])
    expect(params).toEqual([{ q: 'storage', mode: 'both', limit: '20' }])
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

  it('finds by words, meaning or both', async () => {
    const { params, box } = await openSearch((q, _limit, p) =>
      results({ query: q, episodes: p.mode === 'exact' ? [] : [BATTERIES] }),
    )
    const toggle = within(screen.getByRole('group', { name: 'Find by' }))
    expect(toggle.getByRole('button', { name: 'Both' })).toHaveAttribute('aria-pressed', 'true')
    await userEvent.type(box, 'grid storag')
    await screen.findByText('The battery problem nobody budgets for')

    await userEvent.click(toggle.getByRole('button', { name: 'Exact' }))
    expect(await screen.findByText('Nothing matched “grid storag”.')).toBeInTheDocument()
    expect(params.at(-1)).toMatchObject({ q: 'grid storag', mode: 'exact' })
    // Exact found nothing: Meaning may.
    const hint = screen.getByText(/to find related passages/)
    await userEvent.click(within(hint).getByRole('button', { name: 'Meaning' }))
    await screen.findByText('The battery problem nobody budgets for')
    expect(params.at(-1)).toMatchObject({ mode: 'meaning' })
    expect(toggle.getByRole('button', { name: 'Meaning' })).toHaveAttribute('aria-pressed', 'true')
  })

  it('narrows to a show, dates and a speaker, each removable', async () => {
    const { params, box } = await openSearch(
      (q, _limit, p) => results({ query: q, episodes: p.speaker ? [] : [BATTERIES] }),
      ['Dana', 'Marcus'],
    )
    await userEvent.type(box, 'storage')
    await screen.findByText('The battery problem nobody budgets for')

    await userEvent.click(screen.getByRole('button', { name: 'Filters' }))
    const sheet = within(screen.getByRole('dialog', { name: 'Filters' }))
    await userEvent.selectOptions(sheet.getByRole('combobox', { name: 'Show' }), 'Long Division')
    await waitFor(() => expect(params.at(-1)).toMatchObject({ feed: '2' }))
    await userEvent.type(sheet.getByLabelText('Published from'), '2026-10-01')
    await userEvent.type(sheet.getByLabelText('To'), '2026-10-31')
    await waitFor(() =>
      expect(params.at(-1)).toMatchObject({ feed: '2', from: '2026-10-01', to: '2026-10-31' }),
    )
    await userEvent.click(sheet.getByRole('button', { name: 'Done' }))

    const chips = within(screen.getByRole('list', { name: 'Filters' }))
    expect(chips.getAllByRole('button').map((b) => b.textContent)).toEqual([
      'Long Division ×',
      'Oct 1 – Oct 31 ×',
    ])
    await userEvent.click(chips.getByRole('button', { name: 'Remove filter: Long Division' }))
    await waitFor(() => expect(params.at(-1)).not.toHaveProperty('feed'))
    expect(params.at(-1)).toMatchObject({ from: '2026-10-01', to: '2026-10-31' })

    // A speaker; nothing matched, so the filters can go in one tap.
    await userEvent.click(screen.getByRole('button', { name: 'Filters' }))
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Speaker' }), 'Marcus')
    await userEvent.click(screen.getByRole('button', { name: 'Done' }))
    expect(await screen.findByText('Nothing matched “storage”.')).toBeInTheDocument()
    expect(params.at(-1)).toMatchObject({ speaker: 'Marcus' })
    await userEvent.click(screen.getByRole('button', { name: 'Remove filters' }))
    await screen.findByText('The battery problem nobody budgets for')
    expect(params.at(-1)).toEqual({ q: 'storage', mode: 'both', limit: '20' })
    expect(screen.queryByRole('list', { name: 'Filters' })).toBeNull()
  })

  it('says when no speaker has a name to filter by', async () => {
    await openSearch()
    await userEvent.click(screen.getByRole('button', { name: 'Filters' }))
    expect(await screen.findByText('No speaker has a name yet.')).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Speaker' })).toBeDisabled()
  })

  it('keeps the mode and filters when you come back from an episode', async () => {
    const { params, box } = await openSearch()
    await userEvent.click(screen.getByRole('button', { name: 'Exact' }))
    await userEvent.click(screen.getByRole('button', { name: 'Filters' }))
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Show' }), 'Gridlock')
    await userEvent.click(screen.getByRole('button', { name: 'Done' }))
    await userEvent.type(box, 'storage')
    await userEvent.click(await screen.findByRole('button', { name: /^Marcus, 0:09/ }))
    await userEvent.click(await screen.findByRole('button', { name: '‹ Back' }))
    expect(screen.getByRole('button', { name: 'Exact' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Remove filter: Gridlock' })).toBeInTheDocument()
    expect(params.at(-1)).toMatchObject({ q: 'storage', mode: 'exact', feed: '1' })
  })
})
