import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import type { EpisodeDetail } from '@/api/client'
import { GRIDLOCK, transcribedDetail, TRANSCRIPT } from '@/test/fixtures'
import { audio, metadataLoaded, playTo } from '@/test/media'
import { mockApi } from '@/test/mockApi'
import { renderApp } from '@/test/render'

/** Episode 3, transcribed, opened from a link (with `?t=` if given). */
function openEpisode(path = '/e/3', detail: EpisodeDetail = transcribedDetail(3)) {
  const fetchMock = mockApi({
    'GET /api/feeds': () => [GRIDLOCK],
    'GET /api/episodes/3': () => detail,
    'GET /api/episodes/3/transcript': () => TRANSCRIPT,
    'PUT /api/playback/3': () => new Response(null, { status: 204 }),
  })
  window.history.replaceState(null, '', path)
  renderApp()
  return fetchMock
}

function transcript() {
  return within(screen.getByRole('region', { name: 'Transcript' }))
}

/** A transcript row, by the start of its accessible name ("Marcus, 0:09: …"). */
async function row(name: RegExp) {
  return await screen.findByRole('button', { name })
}

/** The find bar's "2 of 14". */
function findStatus() {
  return within(screen.getByRole('search')).getByRole('status')
}

function nowRow() {
  return document.querySelector('.seg[aria-current="true"]')
}

/** Hold a finger on `el` for a long press, then lift it. */
async function hold(el: Element) {
  const pointer = { pointerId: 1, button: 0, pointerType: 'touch', clientX: 50, clientY: 50 }
  fireEvent.pointerDown(el, pointer)
  await act(() => new Promise((r) => setTimeout(r, 550)))
  fireEvent.pointerUp(el, pointer)
  fireEvent.click(el)
}

describe('Transcript', () => {
  it('shows turns with names, and times at turns and new minutes', async () => {
    openEpisode()
    const marcus = await row(/^Marcus, 0:09: It can't, not without storage\.$/)
    // A guessed name looks like a guess.
    expect(within(marcus).getByText('Marcus?')).toHaveClass('guessed')
    expect(within(marcus).getByText('0:09')).toBeInTheDocument()
    // The same turn: no name, and no time in the same minute.
    const same = await row(/^Marcus, 0:12: That's the part/)
    expect(within(same).queryByText('Marcus?')).toBeNull()
    expect(within(same).queryByText('0:12')).toBeNull()
    expect(within(await row(/^Dana, 1:05/)).getByText('1:05')).toBeInTheDocument()
    // Not playing: no marker.
    expect(nowRow()).toBeNull()
  })

  it('plays from a tapped line, and marks the line and word being heard', async () => {
    openEpisode()
    await userEvent.click(await row(/^Marcus, 0:09/))
    expect(audio().getAttribute('src')).toBe('/api/audio/3')
    metadataLoaded(4320)
    expect(audio().currentTime).toBe(9)

    playTo(10.3)
    await waitFor(() => expect(nowRow()).toHaveAccessibleName(/^Marcus, 0:09/))
    expect(document.querySelector('.w.now')).toHaveTextContent(/^without$/)
    playTo(12.6)
    await waitFor(() => expect(nowRow()).toHaveAccessibleName(/^Marcus, 0:12/))
    expect(document.querySelector('.w.now')).toHaveTextContent(/^That's$/)
    // Following along keeps it in view.
    expect(window.scrollTo).toHaveBeenCalled()
  })

  it('plays from a held word', async () => {
    openEpisode()
    const word = within(await row(/^Dana, 1:05/)).getByText('cheaper')
    await hold(word)
    metadataLoaded(4320)
    // "Right, and the storage gets cheaper": the 6th word, 0.4 s apart.
    expect(audio().currentTime).toBeCloseTo(67)
    expect(word).toHaveClass('flash')
  })

  it("offers a line's actions from its time", async () => {
    const writeText = vi.fn<(text: string) => Promise<void>>(() => Promise.resolve())
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    openEpisode()
    await hold(within(await row(/^Marcus, 0:09/)).getByText('0:09'))
    const sheet = await screen.findByRole('dialog', { name: 'Marcus?, 0:09' })
    // Holding isn't tapping: nothing started playing.
    expect(audio().getAttribute('src')).toBeNull()

    await userEvent.click(within(sheet).getByRole('button', { name: 'Copy link to this moment' }))
    expect(writeText).toHaveBeenCalledWith(`${window.location.origin}/e/3?t=9`)
    expect(await screen.findByText('Link copied')).toBeInTheDocument()

    await hold(within(await row(/^Marcus, 0:09/)).getByText('0:09'))
    await userEvent.click(await screen.findByRole('button', { name: 'Copy text' }))
    expect(writeText).toHaveBeenLastCalledWith("It can't, not without storage.")
  })

  it('stops following when scrolled by hand, until Back to now', async () => {
    openEpisode()
    await userEvent.click(await row(/^Dana, 0:02/))
    metadataLoaded(4320)
    playTo(3)
    await waitFor(() => expect(nowRow()).not.toBeNull())
    expect(screen.queryByRole('button', { name: 'Back to now' })).toBeNull()

    fireEvent.wheel(transcript().getByRole('button', { name: /^Marcus, 0:09/ }))
    const back = await screen.findByRole('button', { name: 'Back to now' })
    vi.mocked(window.scrollTo).mockClear()
    playTo(9.5)
    await waitFor(() => expect(nowRow()).toHaveAccessibleName(/^Marcus, 0:09/))
    expect(window.scrollTo).not.toHaveBeenCalled()

    await userEvent.click(back)
    expect(screen.queryByRole('button', { name: 'Back to now' })).toBeNull()
    expect(window.scrollTo).toHaveBeenCalled()
  })

  it('opens a link to a moment there, from a cold start', async () => {
    openEpisode('/e/3?t=66')
    await waitFor(() => expect(nowRow()).toHaveAccessibleName(/^Dana, 1:05/))
    expect(audio().getAttribute('src')).toBe('/api/audio/3')
    metadataLoaded(4320)
    expect(audio().currentTime).toBe(66)
    expect(audio().paused).toBe(true)
  })

  it('finds in the transcript', async () => {
    openEpisode()
    await userEvent.click(await screen.findByRole('button', { name: 'Find in transcript' }))
    const field = screen.getByRole('searchbox', { name: 'Find in transcript' })
    expect(field).toHaveFocus()

    await userEvent.type(field, 'STORAGE')
    expect(findStatus()).toHaveTextContent('1 of 2')
    const matches = () => [...document.querySelectorAll('.find')].map((el) => el.className)
    expect(matches()).toEqual(['find current', 'find'])
    await userEvent.keyboard('{Enter}')
    expect(findStatus()).toHaveTextContent('2 of 2')
    expect(matches()).toEqual(['find', 'find current'])
    await userEvent.click(screen.getByRole('button', { name: 'Next match' }))
    expect(findStatus()).toHaveTextContent('1 of 2')

    await userEvent.clear(field)
    await userEvent.type(field, 'batteries')
    expect(findStatus()).toHaveTextContent('No matches')
    await userEvent.keyboard('{Escape}')
    expect(screen.queryByRole('searchbox')).toBeNull()
    expect(document.querySelector('.find')).toBeNull()
  })
})
