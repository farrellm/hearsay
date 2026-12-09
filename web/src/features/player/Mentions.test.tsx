import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import type { EpisodeDetail, Mention } from '@/api/client'
import { GRIDLOCK, transcribedDetail, TRANSCRIPT } from '@/test/fixtures'
import { audio, metadataLoaded } from '@/test/media'
import { mockApi, sentJson } from '@/test/mockApi'
import { renderApp } from '@/test/render'

function book(id: number, t: number, data: Partial<Mention['data']> = {}): Mention {
  return {
    id,
    kind: 'book',
    t,
    quote: 'you have to read The Power Broker',
    data: {
      title: 'The Power Broker',
      author: 'Robert Caro',
      speaker: null,
      recommended_by: null,
      sentiment: 'mentions',
      ...data,
    },
  }
}

function openEpisode(detail: EpisodeDetail, mentions: Mention[], after?: EpisodeDetail) {
  let current = detail
  const fetchMock = mockApi({
    'GET /api/feeds': () => [GRIDLOCK],
    'GET /api/episodes/3': () => current,
    'GET /api/episodes/3/transcript': () => TRANSCRIPT,
    'GET /api/episodes/3/items': () => mentions,
    'POST /api/episodes/3/process': () => {
      if (after) current = after
      return new Response(null, { status: 204 })
    },
  })
  window.history.replaceState(null, '', '/e/3')
  renderApp()
  return fetchMock
}

describe('Mentions on the episode screen', () => {
  it('lists the books mentioned, with who brought them up and how', async () => {
    openEpisode(transcribedDetail(3, { state: 'extracted' }), [
      book(1, 9, { speaker: 'S1', sentiment: 'recommends' }),
      book(2, 65, {
        title: 'Thinking in Systems',
        author: null,
        speaker: 'S2',
        sentiment: 'criticizes',
      }),
      book(3, 3700, { title: 'Dune', recommended_by: 'Frank', sentiment: 'mentions' }),
    ])
    expect(await screen.findByText(/✓ Scanned/)).toBeInTheDocument()
    const list = await screen.findByText('3 books mentioned')
    await userEvent.click(list)
    const books = screen.getAllByRole('button', { name: /^\d+:\d\d/ })
    expect(books.map((b) => b.textContent)).toEqual([
      '0:09The Power BrokerRobert CaroRecommended by Marcus?you have to read The Power Broker',
      '1:05Thinking in SystemsCriticized by Speaker 3you have to read The Power Broker',
      '1:01:40DuneRobert CaroMentioned by Frankyou have to read The Power Broker',
    ])
  })

  it('opens a mention at its moment', async () => {
    openEpisode(transcribedDetail(3, { state: 'extracted' }), [book(1, 65)])
    await userEvent.click(await screen.findByText('1 book mentioned'))
    await userEvent.click(screen.getByRole('button', { name: /^1:05/ }))
    expect(audio().paused).toBe(false)
    metadataLoaded(4320)
    expect(audio().currentTime).toBe(65)
  })

  it('shows nothing when no book was found', async () => {
    openEpisode(transcribedDetail(3, { state: 'extracted' }), [])
    expect(await screen.findByText(/✓ Scanned/)).toBeInTheDocument()
    expect(screen.queryByText(/mentioned$/)).toBeNull()
  })

  it('says when scanning failed, and tries again', async () => {
    const fetchMock = openEpisode(
      transcribedDetail(3, {
        state: 'indexed',
        stage: 'extract:book',
        task: 'error',
        error: "Couldn't scan for mentions: The model declined to read this transcript",
      }),
      [],
      transcribedDetail(3, { state: 'indexed', stage: 'extract:book', task: 'pending' }),
    )
    const problem = within(await screen.findByRole('region', { name: 'Problem' }))
    expect(
      problem.getByText("Couldn't scan for mentions: The model declined to read this transcript"),
    ).toBeInTheDocument()
    await userEvent.click(problem.getByRole('button', { name: 'Try again' }))
    expect(sentJson(fetchMock, 'POST /api/episodes/3/process')).toEqual({ now: true })
    expect(await screen.findByText(/✓ Searchable/)).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Problem' })).toBeNull()
  })
})
