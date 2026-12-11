import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import type { BookDetail, BookMentionRow, BookSummary, Work } from '@/api/client'
import { GRIDLOCK, transcribedDetail, TRANSCRIPT } from '@/test/fixtures'
import { type Handler, mockApi, sentJson, serverEvents } from '@/test/mockApi'
import { renderApp } from '@/test/render'

const CARO: Work = {
  ref: '/works/OL4195860W',
  title: 'The power broker: Robert Moses and the fall of New York',
  author: 'Robert A. Caro',
  year: 1974,
  cover: 253659,
}

const MEADOWS: Work = {
  ref: '/works/OL3737036W',
  title: 'Thinking in systems',
  author: 'Donella H. Meadows',
  year: 2008,
  cover: null,
}

function summary(id: number, changes: Partial<BookSummary> = {}): BookSummary {
  return {
    id,
    state: 'resolved',
    title: 'The Power Broker',
    author: 'Robert A. Caro',
    image: 'c'.repeat(64),
    type: null,
    episodes: 4,
    recommended: 4,
    guest: 0,
    host: 0,
    last_at: '2026-10-28T14:00:00+00:00',
    ...changes,
  }
}

function mention(id: number, t: number, changes: Partial<BookMentionRow> = {}): BookMentionRow {
  return {
    id,
    episode_id: 3,
    episode_title: 'The battery problem nobody budgets for',
    feed_title: 'Gridlock',
    published_at: '2026-10-28T14:00:00+00:00',
    artwork: null,
    t,
    quote: 'you have to read The Power Broker',
    data: {
      title: 'The Power Broker',
      author: 'Robert Caro',
      speaker: 'S1',
      recommended_by: null,
      sentiment: 'recommends',
    },
    speaker: { label: 'S1', name: 'Marcus', guessed: true },
    ...changes,
  }
}

function detail(id: number, changes: Partial<BookDetail> = {}): BookDetail {
  return {
    id,
    kind: 'book',
    state: 'resolved',
    title: 'The Power Broker',
    author: 'Robert A. Caro',
    year: 1974,
    image: 'c'.repeat(64),
    candidates: [],
    url: 'https://openlibrary.org/works/OL4195860W',
    mentions: [
      mention(11, 65),
      mention(12, 3700, {
        speaker: null,
        data: { ...mention(12, 0).data, speaker: null, sentiment: 'mentions' },
      }),
    ],
    ...changes,
  }
}

function openBooks(routes: Record<string, Handler>) {
  const fetchMock = mockApi({
    'GET /api/feeds': () => [GRIDLOCK],
    'GET /api/episodes/3': () => transcribedDetail(3, { state: 'extracted' }),
    'GET /api/episodes/3/transcript': () => TRANSCRIPT,
    'GET /api/episodes/3/items': () => [],
    ...routes,
  })
  window.history.replaceState(null, '', '/')
  const view = renderApp()
  return { fetchMock, view }
}

async function toBooksTab() {
  await userEvent.click(screen.getByRole('button', { name: 'Books' }))
}

function requested(fetchMock: ReturnType<typeof mockApi>, prefix: string): string[] {
  return fetchMock.mock.calls
    .map(([input]) => (input instanceof Request ? input.url : input.toString()))
    .filter((url) => url.startsWith(prefix))
}

describe('The Books tab', () => {
  it('lists each book with its author and how often it comes up', async () => {
    openBooks({
      'GET /api/entities': () => [
        summary(1),
        summary(2, {
          state: 'unresolved',
          title: 'Thinking in Systems',
          author: null,
          image: null,
          episodes: 1,
          recommended: 0,
        }),
        summary(3, { title: 'Dune', author: 'Frank Herbert', episodes: 3, recommended: 1 }),
      ],
    })
    await toBooksTab()
    const rows = await screen.findAllByRole('button', { name: /episode/ })
    expect(rows.map((r) => r.textContent)).toEqual([
      'The Power BrokerRobert A. CaroRecommended in 4 episodes',
      '?Thinking in SystemsMentioned in 1 episode',
      'DuneFrank HerbertMentioned in 3 episodes, recommended in 1',
    ])
  })

  it('sorts by the most mentioned, and keeps the sort when you come back', async () => {
    const { fetchMock } = openBooks({
      'GET /api/entities': () => [summary(1)],
      'GET /api/entities/1': () => detail(1),
    })
    await toBooksTab()
    const sort = within(await screen.findByRole('group', { name: 'Sort' }))
    expect(sort.getByRole('button', { name: 'Recent' })).toHaveAttribute('aria-pressed', 'true')
    await userEvent.click(sort.getByRole('button', { name: 'Most mentioned' }))
    await waitFor(() =>
      expect(requested(fetchMock, '/api/entities?')).toContain(
        '/api/entities?kind=book&sort=mentions',
      ),
    )
    await userEvent.click(screen.getByRole('button', { name: /The Power Broker/ }))
    await userEvent.click(await screen.findByRole('button', { name: '‹ Books' }))
    expect(
      within(await screen.findByRole('group', { name: 'Sort' })).getByRole('button', {
        name: 'Most mentioned',
      }),
    ).toHaveAttribute('aria-pressed', 'true')
  })

  it('says when there are no books yet', async () => {
    openBooks({ 'GET /api/entities': () => [] })
    await toBooksTab()
    expect(await screen.findByText('No books yet')).toBeInTheDocument()
  })

  it('refreshes when a book has been looked up', async () => {
    let books = [summary(1, { state: 'pending', image: null })]
    const events = serverEvents()
    openBooks({ 'GET /api/entities': () => books })
    await toBooksTab()
    expect(await screen.findByText('The Power Broker')).toBeInTheDocument()
    books = [summary(1, { title: 'The power broker' })]
    events.send({ type: 'books' })
    expect(await screen.findByText('The power broker')).toBeInTheDocument()
  })
})

describe("A book's page", () => {
  async function openBook(book: BookDetail, routes: Record<string, Handler> = {}) {
    const opened = openBooks({
      'GET /api/entities': () => [summary(book.id, { title: book.title, state: book.state })],
      [`GET /api/entities/${book.id}`]: () => book,
      ...routes,
    })
    await toBooksTab()
    await userEvent.click(await screen.findByRole('button', { name: new RegExp(book.title) }))
    await screen.findByRole('heading', { name: book.title })
    return opened
  }

  it('shows the book, its Open Library link and each mention, opening its moment', async () => {
    await openBook(detail(1))
    expect(screen.getByRole('link', { name: 'Open Library' })).toHaveAttribute(
      'href',
      'https://openlibrary.org/works/OL4195860W',
    )
    const mentions = within(screen.getByRole('list', { name: 'Mentions' }))
    const rows = mentions.getAllByRole('button', { name: /^The battery problem/ })
    expect(rows.map((r) => r.getAttribute('aria-label'))).toEqual([
      'The battery problem nobody budgets for, 1:05: Recommended by Marcus?. you have to read The Power Broker',
      'The battery problem nobody budgets for, 1:01:40: Mentioned. you have to read The Power Broker',
    ])
    const [first] = rows
    if (!first) throw new Error('no mentions')
    await userEvent.click(first)
    expect(window.location.pathname + window.location.search).toBe('/e/3?t=65')
    const episode = transcribedDetail(3)
    expect(await screen.findByRole('heading', { name: episode.title ?? '' })).toBeInTheDocument()
  })

  it("asks which book an unresolved one is, and moves to the book it's merged into", async () => {
    const { fetchMock } = await openBook(
      detail(2, {
        state: 'unresolved',
        title: 'Power Brokr',
        author: null,
        year: null,
        image: null,
        url: null,
        candidates: [CARO, MEADOWS],
      }),
      {
        'PATCH /api/entities/2': () => ({ id: 1 }),
        'GET /api/entities/1': () => detail(1),
      },
    )
    const which = within(screen.getByRole('region', { name: 'Which book is this?' }))
    await userEvent.click(which.getByRole('button', { name: /^The power broker: Robert Moses/ }))
    expect(sentJson(fetchMock, 'PATCH /api/entities/2')).toEqual({ book: CARO })
    expect(await screen.findByRole('heading', { name: 'The Power Broker' })).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Linked to The power broker')
  })

  it('searches Open Library for the right book', async () => {
    const { fetchMock } = await openBook(
      detail(2, { state: 'unresolved', title: 'Thinking in Systems', candidates: [] }),
      {
        'GET /api/entities/lookup': () => [MEADOWS],
        'PATCH /api/entities/2': () => ({ id: 2 }),
      },
    )
    expect(screen.getByText('Open Library had nothing close.')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Search Open Library' }))
    const picker = within(screen.getByRole('dialog', { name: 'Which book is this?' }))
    expect(picker.getByRole('searchbox', { name: 'Search Open Library' })).toHaveValue(
      'Thinking in Systems',
    )
    await userEvent.click(
      await picker.findByRole('button', { name: 'Thinking in systems, Donella H. Meadows, 2008' }),
    )
    expect(requested(fetchMock, '/api/entities/lookup')).toContain(
      '/api/entities/lookup?kind=book&q=Thinking+in+Systems',
    )
    expect(sentJson(fetchMock, 'PATCH /api/entities/2')).toEqual({ book: MEADOWS })
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('hides a wrong mention, with Undo', async () => {
    const { fetchMock } = await openBook(detail(1), {
      'PATCH /api/items/11': (init) => ({
        id: 11,
        entity_id: 1,
        hidden: (JSON.parse(init?.body as string) as { hidden: boolean }).hidden,
      }),
    })
    await userEvent.click(screen.getByRole('button', { name: 'More for the mention at 1:05' }))
    await userEvent.click(screen.getByRole('button', { name: 'Not a book mention' }))
    expect(sentJson(fetchMock, 'PATCH /api/items/11')).toEqual({ hidden: true })
    const toast = within(await screen.findByRole('status'))
    expect(toast.getByText('Hidden')).toBeInTheDocument()
    await userEvent.click(toast.getByRole('button', { name: 'Undo' }))
    expect(sentJson(fetchMock, 'PATCH /api/items/11')).toEqual({ hidden: false })
  })

  it('moves one mention to a different book', async () => {
    const { fetchMock } = await openBook(detail(1), {
      'GET /api/entities/lookup': () => [MEADOWS],
      'PATCH /api/items/12': () => ({ id: 12, entity_id: 7, hidden: false }),
    })
    await userEvent.click(screen.getByRole('button', { name: 'More for the mention at 1:01:40' }))
    await userEvent.click(screen.getByRole('button', { name: 'A different book…' }))
    const picker = within(screen.getByRole('dialog', { name: 'Which book is this?' }))
    const box = picker.getByRole('searchbox', { name: 'Search Open Library' })
    await userEvent.clear(box)
    await userEvent.type(box, 'meadows systems')
    await waitFor(() =>
      expect(requested(fetchMock, '/api/entities/lookup')).toContain(
        '/api/entities/lookup?kind=book&q=meadows+systems',
      ),
    )
    await userEvent.click(await picker.findByRole('button', { name: /^Thinking in systems/ }))
    expect(sentJson(fetchMock, 'PATCH /api/items/12')).toEqual({ book: MEADOWS })
    expect(await screen.findByRole('status')).toHaveTextContent('Moved to Thinking in systems')
  })
})
