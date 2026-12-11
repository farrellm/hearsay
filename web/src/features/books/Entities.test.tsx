import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import type { BookSummary, EntityDetail, EntityMentionRow } from '@/api/client'
import { GRIDLOCK, transcribedDetail, TRANSCRIPT } from '@/test/fixtures'
import { type Handler, mockApi, sentJson } from '@/test/mockApi'
import { renderApp } from '@/test/render'

function summary(id: number, changes: Partial<BookSummary> = {}): BookSummary {
  return {
    id,
    state: 'named',
    title: 'Contested Streets',
    author: null,
    type: 'film',
    image: null,
    episodes: 1,
    recommended: 0,
    guest: 0,
    host: 0,
    last_at: '2026-10-28T14:00:00+00:00',
    ...changes,
  }
}

function mention(id: number, t: number, data: EntityMentionRow['data']): EntityMentionRow {
  return {
    id,
    episode_id: 3,
    episode_title: 'The battery problem nobody budgets for',
    feed_title: 'Gridlock',
    published_at: '2026-10-28T14:00:00+00:00',
    artwork: null,
    t,
    quote: 'my guest today is Marcus Lee',
    data,
    speaker: null,
  }
}

const MARCUS: EntityDetail = {
  id: 7,
  kind: 'person',
  state: 'named',
  title: 'Marcus Lee',
  author: null,
  type: null,
  mentions: [mention(21, 5, { name: 'Marcus Lee', role: 'guest' })],
  credits: [
    {
      episode_id: 4,
      episode_title: 'Margins of error',
      feed_title: 'Long Division',
      published_at: '2026-11-02T14:00:00+00:00',
      artwork: null,
      role: 'guest',
      href: null,
    },
  ],
}

function openTab(routes: Record<string, Handler>) {
  const fetchMock = mockApi({
    'GET /api/feeds': () => [GRIDLOCK],
    'GET /api/episodes/3': () => transcribedDetail(3, { state: 'extracted' }),
    'GET /api/episodes/3/transcript': () => TRANSCRIPT,
    'GET /api/episodes/3/items': () => [],
    'GET /api/episodes/4': () => transcribedDetail(4, { state: 'extracted' }),
    'GET /api/episodes/4/transcript': () => TRANSCRIPT,
    'GET /api/episodes/4/items': () => [],
    ...routes,
  })
  window.history.replaceState(null, '', '/')
  renderApp()
  return fetchMock
}

async function toSegment(name: 'Media' | 'People') {
  await userEvent.click(screen.getByRole('button', { name: 'Books' }))
  const segments = within(await screen.findByRole('group', { name: 'Show' }))
  await userEvent.click(segments.getByRole('button', { name }))
}

function requested(fetchMock: ReturnType<typeof mockApi>, prefix: string): string[] {
  return fetchMock.mock.calls
    .map(([input]) => (input instanceof Request ? input.url : input.toString()))
    .filter((url) => url.startsWith(prefix))
}

describe('The Media and People segments', () => {
  it('lists films with their type and creator', async () => {
    const fetchMock = openTab({
      'GET /api/entities': () => [
        summary(1, { author: 'Cosmo Bjorkenheim', episodes: 2 }),
        summary(2, { title: 'Road Congestion', type: 'paper' }),
      ],
    })
    await toSegment('Media')
    expect(await screen.findByText('Road Congestion')).toBeInTheDocument()
    await waitFor(() =>
      expect(requested(fetchMock, '/api/entities?')).toContain(
        '/api/entities?kind=media&sort=recent',
      ),
    )
    const rows = screen.getAllByRole('button', { name: /Mentioned in/ })
    expect(rows.map((r) => r.textContent)).toEqual([
      'Contested StreetsFilm, Cosmo BjorkenheimMentioned in 2 episodes',
      'Road CongestionPaperMentioned in 1 episode',
    ])
  })

  it('lists people with how they come up, and says when there are none', async () => {
    let people: BookSummary[] = []
    openTab({ 'GET /api/entities': () => people })
    await toSegment('People')
    expect(await screen.findByText('No people yet')).toBeInTheDocument()

    people = [
      summary(1, { title: 'Dana Reyes', type: null, episodes: 40, host: 40 }),
      summary(2, { title: 'Marcus Lee', type: null, episodes: 4, guest: 1 }),
      summary(3, { title: 'Robert Moses', type: null, episodes: 2 }),
    ]
    await userEvent.click(screen.getByRole('button', { name: 'Most mentioned' }))
    const rows = await screen.findAllByRole('button', { name: /episode/ })
    expect(rows.map((r) => r.textContent)).toEqual([
      'Dana ReyesHost in 40 episodes',
      'Marcus LeeGuest in 1 episode, mentioned in 3',
      'Robert MosesMentioned in 2 episodes',
    ])
  })
})

describe("A person's page", () => {
  async function openMarcus(routes: Record<string, Handler> = {}) {
    const fetchMock = openTab({
      'GET /api/entities': () => [summary(7, { title: 'Marcus Lee', type: null, guest: 1 })],
      'GET /api/entities/7': () => MARCUS,
      ...routes,
    })
    await toSegment('People')
    await userEvent.click(await screen.findByRole('button', { name: /Marcus Lee/ }))
    await screen.findByRole('heading', { name: 'Marcus Lee' })
    return fetchMock
  }

  it('lists the mentions, each opening its moment, and goes back to People', async () => {
    await openMarcus()
    const mentions = within(screen.getByRole('list', { name: 'Mentions' }))
    const [row] = mentions.getAllByRole('button', { name: /^The battery problem/ })
    expect(row).toHaveAccessibleName(
      'The battery problem nobody budgets for, 0:05: Guest. my guest today is Marcus Lee',
    )
    if (!row) throw new Error('no mention')
    await userEvent.click(row)
    expect(window.location.pathname + window.location.search).toBe('/e/3?t=5')
    await userEvent.click(await screen.findByRole('button', { name: '‹ Back' }))
    await userEvent.click(await screen.findByRole('button', { name: '‹ People' }))
    expect(await screen.findByRole('group', { name: 'Show' })).toBeInTheDocument()
  })

  it('lists the episodes the feeds credit them on, each opening its episode', async () => {
    await openMarcus()
    const credits = within(screen.getByRole('list', { name: 'Credits' }))
    await userEvent.click(credits.getByRole('button', { name: 'Margins of error: Guest' }))
    expect(window.location.pathname + window.location.search).toBe('/e/4')
  })

  it('hides a wrong mention, with Undo', async () => {
    const fetchMock = await openMarcus({
      'PATCH /api/items/21': (init) => ({
        id: 21,
        entity_id: 7,
        hidden: (JSON.parse(init?.body as string) as { hidden: boolean }).hidden,
      }),
    })
    await userEvent.click(screen.getByRole('button', { name: 'More for the mention at 0:05' }))
    await userEvent.click(screen.getByRole('button', { name: 'Not a mention of Marcus Lee' }))
    expect(sentJson(fetchMock, 'PATCH /api/items/21')).toEqual({ hidden: true })
    const toast = within(await screen.findByRole('status'))
    await userEvent.click(toast.getByRole('button', { name: 'Undo' }))
    expect(sentJson(fetchMock, 'PATCH /api/items/21')).toEqual({ hidden: false })
  })
})
