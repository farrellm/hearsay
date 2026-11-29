import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import type { EpisodeDetail, QueueItem } from '@/api/client'
import { episodeDetail, GRIDLOCK, gridlockDetail, queueItem } from '@/test/fixtures'
import { drag, layOutRows, swipe } from '@/test/gestures'
import { audio, metadataLoaded, playTo, playToEnd } from '@/test/media'
import { mockApi, sentJson } from '@/test/mockApi'
import { renderApp } from '@/test/render'

/** The server, with these episodes and Up Next; PUT /api/queue replaces it. */
function server(episodes: EpisodeDetail[], queue: QueueItem[] = []) {
  const routes: Parameters<typeof mockApi>[0] = {
    'GET /api/feeds': () => [GRIDLOCK],
    'GET /api/feeds/1': () => gridlockDetail(),
    'GET /api/queue': () => queue,
    'PUT /api/queue': (init) => {
      const { episode_ids } = JSON.parse(init?.body as string) as { episode_ids: number[] }
      queue = episode_ids.map((id) => queue.find((q) => q.id === id) ?? queueItem(id))
      return queue
    },
    'PATCH /api/feeds/1': () => gridlockDetail().feed,
  }
  for (const e of episodes) {
    routes[`GET /api/episodes/${e.id}`] = () => e
    routes[`PUT /api/playback/${e.id}`] = () => new Response(null, { status: 204 })
  }
  return mockApi(routes)
}

/** From the Library, the show's newest episode (id 3). */
async function openEpisode() {
  await userEvent.click(await screen.findByRole('button', { name: /^Gridlock/ }))
  await userEvent.click(await screen.findByRole('button', { name: /^The battery problem/ }))
}

function dock() {
  const el = document.querySelector<HTMLElement>('.dock')
  if (!el) throw new Error('no dock')
  return within(el)
}

describe('Player', () => {
  it('plays an episode from its screen, and keeps it in the mini-player', async () => {
    server([episodeDetail(3, { title: 'The battery problem nobody budgets for' })])
    renderApp()
    await openEpisode()

    expect(
      await screen.findByRole('heading', { name: 'The battery problem nobody budgets for' }),
    ).toBeInTheDocument()
    expect(window.location.pathname).toBe('/e/3')
    expect(screen.getByText('✓ Downloaded')).toBeInTheDocument()
    // Show notes are text, never the host's markup.
    expect(screen.getByText(/Dana and Marcus on storage\./)).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Play' }))
    expect(audio().getAttribute('src')).toBe('/api/audio/3')
    expect(dock().getByRole('button', { name: 'Pause' })).toBeInTheDocument()
    metadataLoaded(4320)
    playTo(65)
    expect(dock().getByText('1:05')).toBeInTheDocument()
    expect(dock().getByText('−1:10:55')).toBeInTheDocument()

    // Back to the show: the mini-player carries on.
    await userEvent.click(screen.getByRole('button', { name: '‹ Back' }))
    expect(window.location.pathname).toBe('/')
    expect(screen.getByRole('button', { name: 'Check for episodes' })).toBeInTheDocument()
    const mini = dock().getByRole('button', { name: /The battery problem/ })
    expect(dock().getByRole('button', { name: 'Pause' })).toBeInTheDocument()
    await userEvent.click(dock().getByRole('button', { name: 'Pause' }))
    expect(audio().paused).toBe(true)
    expect(dock().getByRole('button', { name: 'Play' })).toBeInTheDocument()

    // Tapping the mini-player opens the player again.
    await userEvent.click(mini)
    expect(await dock().findByRole('slider', { name: 'Playback position' })).toBeInTheDocument()
  })

  it('resumes where playback was, and saves the place as it goes', async () => {
    const fetchMock = server([episodeDetail(3, { playback: playback(754, { speed: 1.5 }) })])
    renderApp()
    await openEpisode()
    await userEvent.click(await screen.findByRole('button', { name: 'Resume from 12:34' }))
    metadataLoaded(4320)
    expect(audio().currentTime).toBe(754)
    expect(audio().playbackRate).toBe(1.5)

    await userEvent.click(dock().getByRole('button', { name: 'Skip back 15 seconds' }))
    expect(audio().currentTime).toBe(739)
    await userEvent.click(dock().getByRole('button', { name: 'Skip forward 30 seconds' }))
    expect(audio().currentTime).toBe(769)

    playTo(800)
    await userEvent.click(dock().getByRole('button', { name: 'Pause' }))
    expect(sentJson(fetchMock, 'PUT /api/playback/3')).toEqual({ position_s: 800 })

    // Past 95%, it counts as played.
    playTo(4300)
    await waitFor(() =>
      expect(sentJson(fetchMock, 'PUT /api/playback/3')).toEqual({
        position_s: 4300,
        finished: true,
      }),
    )
  })

  it('changes speed for the episode, or for the whole show', async () => {
    const fetchMock = server([episodeDetail(3, { default_speed: 1.2 })])
    renderApp()
    await openEpisode()
    await userEvent.click(await screen.findByRole('button', { name: 'Play' }))
    expect(audio().playbackRate).toBe(1.2)

    await userEvent.click(dock().getByRole('button', { name: 'Speed 1.2×' }))
    const sheet = await screen.findByRole('dialog', { name: 'Speed' })
    const slider = within(sheet).getByRole('slider', { name: 'Playback speed' })
    // user-event can't drag a slider; set its value as dragging would.
    fireEvent.change(slider, { target: { value: '1.8' } })
    expect(audio().playbackRate).toBe(1.8)
    expect(sentJson(fetchMock, 'PUT /api/playback/3')).toEqual({ position_s: 0, speed: 1.8 })

    await userEvent.click(
      within(sheet).getByRole('button', { name: 'Use for all episodes of Gridlock' }),
    )
    expect(sentJson(fetchMock, 'PATCH /api/feeds/1')).toEqual({ default_speed: 1.8 })
    expect(await screen.findByText('1.8× for every episode of Gridlock')).toBeInTheDocument()
  })

  it('shows chapters, and plays from one', async () => {
    server([
      episodeDetail(3, {
        chapters: [
          { start: 0, title: 'Intro' },
          { start: 600, title: 'The grid' },
        ],
      }),
    ])
    renderApp()
    await openEpisode()
    const chapters = await screen.findByRole('region', { name: 'Chapters' })
    await userEvent.click(within(chapters).getByRole('button', { name: /The grid/ }))
    expect(audio().paused).toBe(false)
    metadataLoaded(4320)
    expect(audio().currentTime).toBe(600)
    playTo(610)
    expect(within(chapters).getByRole('button', { name: /The grid/ })).toHaveAttribute(
      'aria-current',
      'true',
    )
    await userEvent.click(within(chapters).getByRole('button', { name: /Intro/ }))
    expect(audio().currentTime).toBe(0)
  })

  it('plays the next episode in Up Next when one ends', async () => {
    const fetchMock = server(
      [episodeDetail(3), episodeDetail(2), episodeDetail(1)],
      [queueItem(3), queueItem(2, { finished: true }), queueItem(1)],
    )
    renderApp()
    await openEpisode()
    await userEvent.click(await screen.findByRole('button', { name: 'Play' }))
    metadataLoaded(4320)
    playTo(100)
    playToEnd()
    // Played episodes are skipped.
    await waitFor(() => expect(audio().getAttribute('src')).toBe('/api/audio/1'))
    expect(audio().paused).toBe(false)
    const saved = fetchMock.mock.calls
      .filter(([input, init]) => input === '/api/playback/3' && init?.method === 'PUT')
      .map(([, init]) => JSON.parse(init?.body as string) as unknown)
    expect(saved).toContainEqual({ position_s: 4320, finished: true })
  })

  it('stops at the end of the episode when the sleep timer says so', async () => {
    server([episodeDetail(3), episodeDetail(1)], [queueItem(3), queueItem(1)])
    renderApp()
    await openEpisode()
    await userEvent.click(await screen.findByRole('button', { name: 'Play' }))
    await userEvent.click(dock().getByRole('button', { name: 'Sleep timer' }))
    await userEvent.click(
      within(await screen.findByRole('dialog', { name: 'Sleep timer' })).getByRole('button', {
        name: 'End of episode',
      }),
    )
    expect(dock().getByRole('button', { name: 'Sleep timer: End' })).toBeInTheDocument()
    metadataLoaded(4320)
    playToEnd()
    await waitFor(() =>
      expect(dock().getByRole('button', { name: 'Sleep timer' })).toBeInTheDocument(),
    )
    expect(audio().getAttribute('src')).toBe('/api/audio/3')
  })

  it('opens a link to a moment from a cold start, loaded there and paused', async () => {
    window.history.replaceState(null, '', '/e/3?t=90')
    server([episodeDetail(3, { title: 'Linked' })])
    renderApp()
    expect(await screen.findByRole('heading', { name: 'Linked' })).toBeInTheDocument()
    await waitFor(() => expect(audio().getAttribute('src')).toBe('/api/audio/3'))
    expect(audio().paused).toBe(true)
    metadataLoaded(4320)
    expect(audio().currentTime).toBe(90)
    // Nothing behind it in this app's history: closing goes to the Library.
    await userEvent.click(screen.getByRole('button', { name: '‹ Library' }))
    expect(window.location.pathname).toBe('/')
    expect(await screen.findByRole('button', { name: /^Gridlock/ })).toBeInTheDocument()
  })

  it('brings back the loaded episode after a reload', async () => {
    localStorage.setItem('hearsay.current', '3')
    server([episodeDetail(3, { title: 'Where I was', playback: playback(300) })])
    renderApp()
    expect(await dock().findByRole('button', { name: /Where I was/ })).toBeInTheDocument()
    expect(audio().paused).toBe(true)
    metadataLoaded(4320)
    expect(audio().currentTime).toBe(300)
  })

  it('adds an episode to Up Next from its screen', async () => {
    const fetchMock = server([episodeDetail(3)], [queueItem(1)])
    renderApp()
    await openEpisode()
    await userEvent.click(await screen.findByRole('button', { name: 'Add to Up Next' }))
    expect(sentJson(fetchMock, 'PUT /api/queue')).toEqual({ episode_ids: [1, 3] })
    expect(await screen.findByRole('status')).toHaveTextContent('Added to Up Next')
  })
})

describe('Up Next', () => {
  it('drags to reorder, swipes to remove and clears played episodes', async () => {
    const fetchMock = server(
      [episodeDetail(1)],
      [queueItem(1, { finished: true }), queueItem(2, { position_s: 320 }), queueItem(3)],
    )
    renderApp()
    await userEvent.click(screen.getByRole('button', { name: 'Up Next' }))
    expect(await screen.findByText('Gridlock, 1:06:40 left')).toBeInTheDocument()
    expect(screen.getByText('Gridlock, Played')).toBeInTheDocument()
    layOutRows(screen.getByRole('list'), 64)

    // Dragging Episode 3 up by a row puts it above Episode 2.
    drag(screen.getByRole('button', { name: 'Reorder Episode 3' }), -64)
    await waitFor(() =>
      expect(sentJson(fetchMock, 'PUT /api/queue')).toEqual({ episode_ids: [1, 3, 2] }),
    )
    await waitFor(() => expect(titles()).toEqual(['Episode 1', 'Episode 3', 'Episode 2']))
    // A short drag leaves it where it was.
    const puts = () => fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT').length
    const before = puts()
    drag(screen.getByRole('button', { name: 'Reorder Episode 3' }), 20)

    // The handle's arrow keys move it too.
    screen.getByRole('button', { name: 'Reorder Episode 1' }).focus()
    await userEvent.keyboard('{ArrowDown}')
    await waitFor(() => expect(titles()).toEqual(['Episode 3', 'Episode 1', 'Episode 2']))
    expect(sentJson(fetchMock, 'PUT /api/queue')).toEqual({ episode_ids: [3, 1, 2] })
    expect(puts()).toBe(before + 1)

    // Swiping left removes; the swipe doesn't also open the episode.
    const row = screen.getByRole('button', { name: /^Episode 2/ })
    swipe(row, -100)
    fireEvent.click(row)
    expect(window.location.pathname).toBe('/')
    await waitFor(() =>
      expect(sentJson(fetchMock, 'PUT /api/queue')).toEqual({ episode_ids: [3, 1] }),
    )
    await waitFor(() => expect(titles()).toEqual(['Episode 3', 'Episode 1']))

    await userEvent.click(screen.getByRole('button', { name: 'Clear played' }))
    expect(sentJson(fetchMock, 'PUT /api/queue')).toEqual({ episode_ids: [3] })
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Clear played' })).toBeNull())

    // A row opens its episode.
    await userEvent.click(screen.getByRole('button', { name: /^Episode 3/ }))
    expect(window.location.pathname).toBe('/e/3')
  })

  it('takes a short swipe back without removing anything', async () => {
    const fetchMock = server([], [queueItem(1), queueItem(2)])
    renderApp()
    await userEvent.click(screen.getByRole('button', { name: 'Up Next' }))
    swipe(await screen.findByRole('button', { name: /^Episode 2/ }), -40)
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'PUT')).toBe(false)
  })
})

describe('Swiping an episode on a show page', () => {
  it('adds it to Up Next to the left, and marks it played to the right', async () => {
    const fetchMock = server([episodeDetail(3)], [queueItem(1)])
    renderApp()
    await userEvent.click(await screen.findByRole('button', { name: /^Gridlock/ }))
    const row = await screen.findByRole('button', { name: /^The battery problem/ })

    swipe(row, -100)
    expect(window.location.pathname).toBe('/')
    await waitFor(() =>
      expect(sentJson(fetchMock, 'PUT /api/queue')).toEqual({ episode_ids: [1, 3] }),
    )
    expect(await screen.findByRole('status')).toHaveTextContent('Added to Up Next')

    swipe(row, 100)
    await waitFor(() =>
      expect(sentJson(fetchMock, 'PUT /api/playback/3')).toEqual({
        position_s: expect.any(Number) as number,
        finished: true,
      }),
    )
  })
})

/** The Up Next list's episode titles, top to bottom. */
function titles() {
  return Array.from(document.querySelectorAll('.queue .episode-title'), (el) => el.textContent)
}

function playback(
  position_s: number,
  changes: Partial<NonNullable<EpisodeDetail['playback']>> = {},
) {
  return {
    position_s,
    speed: null,
    finished: false,
    updated_at: '2026-11-01T10:00:00Z',
    ...changes,
  }
}
