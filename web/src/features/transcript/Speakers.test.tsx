import { act, fireEvent, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import type { Speaker } from '@/api/client'
import { GRIDLOCK, gridlockDetail, transcribedDetail, TRANSCRIPT } from '@/test/fixtures'
import { audio } from '@/test/media'
import { mockApi, sentJson } from '@/test/mockApi'
import { renderApp } from '@/test/render'

/** Episode 3, transcribed (Dana, and Marcus as a guess); renaming changes what it answers. */
function openEpisode(feedMap: Record<string, string> = { S1: 'Marcus' }) {
  let speakers: Speaker[] = [
    { label: 'S0', name: 'Dana', guessed: false },
    { label: 'S1', name: 'Marcus', guessed: true },
  ]
  const fetchMock = mockApi({
    'GET /api/feeds': () => [GRIDLOCK],
    'GET /api/feeds/1': () => gridlockDetail({ speaker_map: feedMap }),
    'PATCH /api/feeds/1': () => gridlockDetail().feed,
    'GET /api/episodes/3': () => {
      const detail = transcribedDetail(3)
      return { ...detail, transcript: detail.transcript && { ...detail.transcript, speakers } }
    },
    'GET /api/episodes/3/transcript': () => TRANSCRIPT,
    'GET /api/episodes/3/items': () => [],
    'PATCH /api/episodes/3/speakers': (init) => {
      const { names } = JSON.parse(init?.body as string) as {
        names: Record<string, string | null>
      }
      speakers = speakers.map((s) =>
        s.label in names ? { ...s, name: names[s.label] ?? null, guessed: !names[s.label] } : s,
      )
      return speakers
    },
  })
  window.history.replaceState(null, '', '/e/3')
  renderApp()
  return fetchMock
}

/** Whether the show's settings were changed. */
function patchedShow(fetchMock: ReturnType<typeof mockApi>): boolean {
  return fetchMock.mock.calls.some(
    ([url, init]) => url === '/api/feeds/1' && init?.method === 'PATCH',
  )
}

async function hold(el: Element) {
  const pointer = { pointerId: 1, button: 0, pointerType: 'touch', clientX: 50, clientY: 50 }
  fireEvent.pointerDown(el, pointer)
  await act(() => new Promise((r) => setTimeout(r, 550)))
  fireEvent.pointerUp(el, pointer)
  fireEvent.click(el)
}

describe('Speakers', () => {
  it('confirms a guessed name from its rename sheet, without playing', async () => {
    const fetchMock = openEpisode()
    const marcus = await screen.findByRole('button', { name: /^Marcus, 0:09/ })
    await userEvent.click(within(marcus).getByText('Marcus?'))
    // Tapping the name renames; it doesn't play from the line.
    expect(audio().getAttribute('src')).toBeNull()
    const sheet = await screen.findByRole('dialog', { name: 'Rename Marcus?' })
    expect(sheet).toHaveTextContent('A guess: Gridlock usually calls Speaker 2 Marcus.')
    await userEvent.click(within(sheet).getByRole('button', { name: "Yes, that's Marcus" }))

    expect(sentJson(fetchMock, 'PATCH /api/episodes/3/speakers')).toEqual({
      names: { S1: 'Marcus' },
    })
    expect(await screen.findByRole('status')).toHaveTextContent('Renamed to Marcus')
    // Confirmed: no "?" any more.
    const confirmed = await screen.findByRole('button', { name: /^Marcus, 0:09/ })
    expect(await within(confirmed).findByText('Marcus')).not.toHaveClass('guessed')
    expect(patchedShow(fetchMock)).toBe(false)
  })

  it('renames from the segment actions, and can make it the show’s default', async () => {
    const fetchMock = openEpisode({ S0: 'Dana', S1: 'Marcus' })
    await hold(
      within(await screen.findByRole('button', { name: /^Marcus, 0:09/ })).getByText('0:09'),
    )
    await userEvent.click(await screen.findByRole('button', { name: 'Rename Marcus?' }))
    const sheet = await screen.findByRole('dialog', { name: 'Rename Marcus?' })
    const name = within(sheet).getByLabelText('Name')
    await userEvent.clear(name)
    await userEvent.type(name, 'Priya')
    await userEvent.click(
      within(sheet).getByLabelText('Guess this for Speaker 2 in other episodes of Gridlock'),
    )
    await userEvent.click(within(sheet).getByRole('button', { name: 'Save' }))

    expect(await screen.findByRole('status')).toHaveTextContent('Renamed to Priya')
    expect(sentJson(fetchMock, 'PATCH /api/episodes/3/speakers')).toEqual({
      names: { S1: 'Priya' },
    })
    expect(sentJson(fetchMock, 'PATCH /api/feeds/1')).toEqual({
      speaker_map: { S0: 'Dana', S1: 'Priya' },
    })
    expect(await screen.findByRole('button', { name: /^Priya, 0:09/ })).toBeInTheDocument()
  })

  it('takes a name away', async () => {
    const fetchMock = openEpisode()
    const dana = await screen.findByRole('button', { name: /^Dana, 0:02/ })
    await userEvent.click(within(dana).getByText('Dana'))
    const sheet = await screen.findByRole('dialog', { name: 'Rename Dana' })
    await userEvent.click(within(sheet).getByRole('button', { name: 'Remove name' }))
    expect(sentJson(fetchMock, 'PATCH /api/episodes/3/speakers')).toEqual({ names: { S0: null } })
    expect(await screen.findByRole('button', { name: /^Speaker 1, 0:02/ })).toBeInTheDocument()
    // No PATCH of the show: its defaults weren't asked to change.
    expect(patchedShow(fetchMock)).toBe(false)
  })
})

describe('Show settings: speakers', () => {
  it('saves default names, and hides them when speakers aren’t told apart', async () => {
    const fetchMock = mockApi({
      'GET /api/feeds': () => [GRIDLOCK],
      'GET /api/feeds/1': () => gridlockDetail({ speaker_map: { S1: 'Marcus' } }),
      'PATCH /api/feeds/1': () => gridlockDetail().feed,
    })
    window.history.replaceState(null, '', '/')
    renderApp()
    await userEvent.click(await screen.findByRole('button', { name: /Gridlock/ }))
    await userEvent.click(await screen.findByRole('button', { name: 'Show settings' }))
    const sheet = screen.getByRole('dialog', { name: 'Show settings' })

    expect(within(sheet).getByLabelText('Speaker 2 is usually')).toHaveValue('Marcus')
    // One row past the last named, and at least three.
    expect(within(sheet).getByLabelText('Speaker 3 is usually')).toHaveValue('')
    expect(within(sheet).queryByLabelText('Speaker 4 is usually')).toBeNull()

    await userEvent.type(within(sheet).getByLabelText('Speaker 1 is usually'), 'Dana ')
    await userEvent.tab()
    expect(sentJson(fetchMock, 'PATCH /api/feeds/1')).toEqual({
      speaker_map: { S0: 'Dana', S1: 'Marcus' },
    })

    await userEvent.click(within(sheet).getByLabelText('Tell speakers apart'))
    expect(sentJson(fetchMock, 'PATCH /api/feeds/1')).toEqual({ diarize: false })
  })
})
