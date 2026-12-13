import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import type { EpisodeDetail } from '@/api/client'
import { GRIDLOCK, gridlockDetail, transcribedDetail, TRANSCRIPT } from '@/test/fixtures'
import { metadataLoaded } from '@/test/media'
import { mockApi, sentJson } from '@/test/mockApi'
import { renderApp } from '@/test/render'

/** Episode 3, transcribed from 4320 s of audio; its file was deleted after playing. */
const STREAMED = transcribedDetail(3, { downloaded: false })

function openEpisode(detail: () => EpisodeDetail, onDownload: () => void = () => undefined) {
  const fetchMock = mockApi({
    'GET /api/feeds': () => [GRIDLOCK],
    'GET /api/episodes/3': detail,
    'GET /api/episodes/3/transcript': () => TRANSCRIPT,
    'GET /api/episodes/3/items': () => [],
    'GET /api/feeds/1': () => gridlockDetail(),
    'PUT /api/playback/3': () => new Response(null, { status: 204 }),
    'POST /api/episodes/3/download': () => {
      onDownload()
      return new Response(null, { status: 204 })
    },
  })
  window.history.replaceState(null, '', '/e/3')
  renderApp()
  return fetchMock
}

async function play() {
  await userEvent.click(await screen.findByRole('button', { name: 'Play' }))
}

describe('A streamed copy that differs from the transcribed one', () => {
  it('says the lines may be off, and downloads the original again', async () => {
    let queued = false
    const fetchMock = openEpisode(
      () => (queued ? { ...STREAMED, stage: 'download', task: 'pending' } : STREAMED),
      () => (queued = true),
    )
    expect(await screen.findByText(/Plays from the show's site/)).toHaveTextContent(
      /Plays from the show's site\s+✓ Transcribed/,
    )
    await play()
    metadataLoaded(4320 + 38)

    const note = await screen.findByText(/This copy is 38 s longer/)
    expect(note).toHaveTextContent(
      'This copy is 38 s longer than the one that was transcribed, so lines may be off.',
    )
    await userEvent.click(within(note).getByRole('button', { name: 'Download the original again' }))
    expect(fetchMock).toHaveBeenCalledWith('/api/episodes/3/download', { method: 'POST' })
    await waitFor(() => expect(note).toHaveTextContent('Downloading the original.'))
    expect(within(note).queryByRole('button')).toBeNull()
    expect(screen.getByText(/Queued for download/)).toBeInTheDocument()
  })

  it('says how much shorter, in minutes past a minute and a half', async () => {
    openEpisode(() => STREAMED)
    await play()
    metadataLoaded(4320 - 150)
    expect(await screen.findByText(/This copy is 3 min shorter/)).toBeInTheDocument()
  })

  it('says nothing when the lengths agree', async () => {
    openEpisode(() => STREAMED)
    await play()
    metadataLoaded(4320 + 1.5)
    await screen.findByRole('button', { name: /Pause/ })
    expect(screen.queryByText(/This copy is/)).toBeNull()
  })

  it('offers no Re-download for a stored copy', async () => {
    openEpisode(() => transcribedDetail(3))
    await play()
    metadataLoaded(4320 + 38)
    expect(await screen.findByText(/This copy is 38 s longer/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Download the original again' })).toBeNull()
  })
})

describe('Storage', () => {
  it('keeps a show’s audio forever, or for 30 days after playing', async () => {
    const fetchMock = mockApi({
      'GET /api/feeds': () => [GRIDLOCK],
      'GET /api/feeds/1': () => gridlockDetail(),
      'PATCH /api/feeds/1': () => gridlockDetail().feed,
    })
    renderApp()
    await userEvent.click(await screen.findByRole('button', { name: /Gridlock/ }))
    await userEvent.click(await screen.findByRole('button', { name: 'Show settings' }))
    const sheet = screen.getByRole('dialog', { name: 'Show settings' })
    const storage = within(within(sheet).getByRole('group', { name: 'Storage' }))
    expect(
      storage.getByRole('radio', { name: 'Keep audio for 30 days after playing' }),
    ).toBeChecked()
    expect(storage.getByText('Keep forever if you want timestamps to stay exact.')).toBeVisible()

    await userEvent.click(storage.getByRole('radio', { name: 'Keep audio forever' }))
    expect(sentJson(fetchMock, 'PATCH /api/feeds/1')).toEqual({ audio_keep_days: null })
  })
})
