import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import type { EpisodeDetail } from '@/api/client'
import { episodeDetail, episodeSummary, GRIDLOCK, gridlockDetail } from '@/test/fixtures'
import { mockApi, sentJson } from '@/test/mockApi'
import { renderApp } from '@/test/render'

/** Episode 3's screen, opened from a link; `after` is what it looks like once processed. */
function openEpisode(before: EpisodeDetail, after: EpisodeDetail = before) {
  let current = before
  const fetchMock = mockApi({
    'GET /api/feeds': () => [GRIDLOCK],
    'GET /api/episodes/3': () => current,
    'POST /api/episodes/3/process': () => {
      current = after
      return new Response(null, { status: 204 })
    },
  })
  window.history.replaceState(null, '', '/e/3')
  renderApp()
  return fetchMock
}

function transcriptState() {
  return within(screen.getByRole('region', { name: 'Transcript' }))
}

describe('Transcription on the episode screen', () => {
  it('starts a session with Transcribe now', async () => {
    const fetchMock = openEpisode(
      episodeDetail(3),
      episodeDetail(3, {
        stage: 'transcribe',
        task: 'pending',
        now: true,
        session: { state: 'starting', step: 'Allocating a T4', gpu: 'T4', error: null },
      }),
    )
    await userEvent.click(await screen.findByRole('button', { name: 'Transcribe now' }))
    expect(sentJson(fetchMock, 'POST /api/episodes/3/process')).toEqual({ now: true })
    expect(await screen.findByText('Starting a transcription session.')).toBeInTheDocument()
    expect(transcriptState().getByText('Allocating a T4…')).toBeInTheDocument()
    expect(transcriptState().queryByRole('button')).toBeNull()
  })

  it('offers Transcribe now while waiting for the next session', async () => {
    openEpisode(episodeDetail(3, { stage: 'transcribe', task: 'pending' }))
    expect(await screen.findByText('Waiting for the next session.')).toBeInTheDocument()
    expect(transcriptState().getByRole('button', { name: 'Transcribe now' })).toBeInTheDocument()
  })

  it('shows progress while transcribing', async () => {
    openEpisode(
      episodeDetail(3, {
        stage: 'transcribe',
        task: 'running',
        now: false,
        progress: { status: 'running', stage: 'asr', progress: 0.634 },
      }),
    )
    expect(await screen.findByText('Transcribing, 63%')).toBeInTheDocument()
    expect(screen.getByRole('progressbar', { name: 'Transcription' })).toHaveAttribute(
      'aria-valuenow',
      '63',
    )
  })

  it('says why it failed, and tries again', async () => {
    const fetchMock = openEpisode(
      episodeDetail(3, {
        stage: 'transcribe',
        task: 'error',
        error: "Transcription failed: the audio file couldn't be decoded.",
      }),
      episodeDetail(3, { stage: 'transcribe', task: 'pending', now: true }),
    )
    expect(
      await screen.findByText("Transcription failed: the audio file couldn't be decoded."),
    ).toBeInTheDocument()
    await userEvent.click(transcriptState().getByRole('button', { name: 'Try again' }))
    expect(sentJson(fetchMock, 'POST /api/episodes/3/process')).toEqual({ now: true })
    expect(await screen.findByText('Starting a transcription session.')).toBeInTheDocument()
  })

  it('says when the session failed to start', async () => {
    openEpisode(
      episodeDetail(3, {
        stage: 'transcribe',
        task: 'pending',
        now: true,
        session: {
          state: 'ended',
          step: null,
          gpu: null,
          error: "Session start failed: Colab wouldn't start a T4 session.",
        },
      }),
    )
    expect(
      await screen.findByText("Session start failed: Colab wouldn't start a T4 session."),
    ).toBeInTheDocument()
  })

  it('marks a transcribed episode', async () => {
    openEpisode(
      episodeDetail(3, {
        state: 'transcribed',
        stage: 'transcribe',
        task: 'done',
        transcript: {
          version: 1,
          language: 'en',
          word_count: 10512,
          created_at: '2026-11-29T10:00:00+00:00',
        },
      }),
    )
    expect(await screen.findByText(/✓ Transcribed/)).toBeInTheDocument()
    expect(transcriptState().getByText(/Transcribed, 10,512 words/)).toBeInTheDocument()
    expect(transcriptState().queryByRole('button')).toBeNull()
  })
})

describe('Transcription on a show page', () => {
  it('marks each episode with where it is in the pipeline', async () => {
    const detail = gridlockDetail()
    detail.episodes = [
      episodeSummary(3, { title: 'Being transcribed', stage: 'transcribe', task: 'running' }),
      episodeSummary(2, { title: 'Waiting', stage: 'transcribe', task: 'pending' }),
      episodeSummary(1, { title: 'Done', state: 'transcribed', task: 'done' }),
    ]
    mockApi({ 'GET /api/feeds': () => [GRIDLOCK], 'GET /api/feeds/1': () => detail })
    renderApp()
    await userEvent.click(await screen.findByRole('button', { name: /^Gridlock/ }))
    expect(await screen.findByRole('img', { name: 'Transcribing' })).toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'Waiting' })).toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'Transcribed' })).toBeInTheDocument()
  })
})
