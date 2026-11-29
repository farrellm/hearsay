import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import type { SessionSettings, SessionStatus } from '@/api/client'
import { episodeDetail, GRIDLOCK, IDLE_SESSION, sessionStatus } from '@/test/fixtures'
import { apiError, mockApi, sentJson, serverEvents } from '@/test/mockApi'
import { renderApp } from '@/test/render'

import { chip, formatWhen, nextStart, units } from './model'

const WAITING = sessionStatus({
  waiting: { episodes: 6, seconds: 5 * 3600, unknown: 0 },
  estimate: { gpu: 'T4', real_time_factor: 12, rate: 1.8, gpu_seconds: 1500, units: 0.75 },
  rules: { ...IDLE_SESSION.rules, next_start: '2026-11-29T21:40:00' },
})

const TRANSCRIBING = sessionStatus({
  session: {
    id: 4,
    gpu: 'T4',
    state: 'ready',
    started_at: new Date(Date.now() - 18 * 60_000).toISOString(),
    ready_at: null,
    unit_rate: 1.71,
    started_by: 'backlog',
  },
  current: {
    episode: 3,
    title: 'The battery problem',
    feed_title: 'Gridlock',
    status: 'running',
    stage: 'asr',
    progress: 0.63,
  },
  done: 1,
  waiting: { episodes: 6, seconds: 5 * 3600, unknown: 0 },
})

const SETTINGS: SessionSettings = {
  scheduler: {
    min_batch_minutes: 120,
    max_wait_hours: 6,
    idle_grace_minutes: 5,
    max_session_hours: 10,
    gpus: ['T4'],
  },
  budget: { units_per_month: 50, min_balance: 10 },
}

function showApp(status: SessionStatus, routes: Parameters<typeof mockApi>[0] = {}) {
  const fetchMock = mockApi({ 'GET /api/session': () => status, ...routes })
  renderApp()
  return fetchMock
}

async function openSheet(label: string) {
  await userEvent.click(await screen.findByRole('button', { name: label }))
  return within(screen.getByRole('dialog'))
}

describe('the GPU chip', () => {
  it('says what transcription is doing', () => {
    expect(chip(IDLE_SESSION)).toBeNull()
    expect(chip(WAITING)?.label).toBe('5 h waiting')
    expect(chip(TRANSCRIBING)).toEqual({
      label: 'Transcribing 2 of 7',
      alert: false,
      progress: 0.63,
    })
    const live = TRANSCRIBING.session
    if (live === null) throw new Error('TRANSCRIBING has a session')
    expect(chip({ ...TRANSCRIBING, session: { ...live, state: 'starting' } })?.label).toBe(
      'Starting session',
    )
    expect(chip({ ...WAITING, paused: 'budget' })).toMatchObject({
      label: 'Paused: budget',
      alert: true,
    })
    expect(chip({ ...IDLE_SESSION, error: 'Session start failed: no GPU' })).toMatchObject({
      label: 'Session failed',
      alert: true,
    })
    const unknown = { ...WAITING, waiting: { episodes: 2, seconds: 0, unknown: 2 } }
    expect(chip(unknown)?.label).toBe('2 episodes waiting')
  })

  it('reads units and times the way the sheet says them', () => {
    expect(units(1)).toBe('1 unit')
    expect(units(1.24)).toBe('1.2 units')
    expect(units(14.4)).toBe('14 units')
    expect(units(0.01, 'compute unit')).toBe('under 0.1 compute units')
    const now = new Date('2026-11-29T12:00:00')
    expect(formatWhen('2026-11-29T21:40:00', now)).toBe('9:40 pm')
    expect(formatWhen('2026-11-30T09:05:00', now)).toBe('Nov 30, 9:05 am')
  })

  it('says when the next session starts', () => {
    expect(nextStart(WAITING)).toMatch(/^Starts on its own when 2 h is waiting, or by .*9:40 pm\.$/)
    expect(nextStart({ ...WAITING, paused: 'budget' })).toBe(
      "This month's budget is used up. Automatic sessions resume on Dec 1.",
    )
    expect(nextStart(TRANSCRIBING)).toBeNull()
  })

  it('is hidden with nothing waiting, and follows the live status', async () => {
    const events = serverEvents()
    showApp(IDLE_SESSION)
    await screen.findByRole('heading', { name: 'Library' })
    expect(screen.queryByRole('button', { name: /waiting|Transcribing/ })).toBeNull()

    events.send({ type: 'session', ...WAITING })
    expect(await screen.findByRole('button', { name: '5 h waiting' })).toBeInTheDocument()
    events.send({ type: 'session', ...TRANSCRIBING })
    expect(await screen.findByRole('button', { name: 'Transcribing 2 of 7' })).toBeInTheDocument()
  })
})

describe('the Session sheet', () => {
  it('shows the session, what waits and the budget, and stops it', async () => {
    const fetchMock = showApp(TRANSCRIBING, {
      'DELETE /api/session': () => new Response(null, { status: 204 }),
    })
    const sheet = await openSheet('Transcribing 2 of 7')
    expect(sheet.getByRole('heading', { name: 'Transcribing' })).toBeInTheDocument()
    expect(sheet.getByText('Gridlock: The battery problem')).toBeInTheDocument()
    expect(sheet.getByText('63%')).toBeInTheDocument()
    expect(sheet.getByText('T4, running for 18 min, 1 episode done')).toBeInTheDocument()
    expect(sheet.getByText('Waiting: 6 episodes, about 5 h')).toBeInTheDocument()
    expect(sheet.getByText('This month: 14 of 50 compute units')).toBeInTheDocument()
    expect(sheet.getByText('Account balance: 86 units, keeping 10 in reserve')).toBeInTheDocument()

    await userEvent.click(sheet.getByRole('button', { name: 'Stop session' }))
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/session',
      expect.objectContaining({ method: 'DELETE' }),
    )
  })

  it('starts a session for everything waiting', async () => {
    const fetchMock = showApp(WAITING, {
      'POST /api/session': () => new Response(null, { status: 204 }),
    })
    const sheet = await openSheet('5 h waiting')
    expect(sheet.getByText('About 25 min of GPU time, 0.8 units')).toBeInTheDocument()
    expect(sheet.getByText(/^Starts on its own when 2 h is waiting/)).toBeInTheDocument()
    await userEvent.click(sheet.getByRole('button', { name: 'Transcribe now' }))
    expect(sentJson(fetchMock, 'POST /api/session')).toEqual({ over_budget: false })
  })

  it('asks before going past the budget', async () => {
    const over = {
      ...WAITING,
      paused: 'budget' as const,
      budget: { ...WAITING.budget, spent: 50.2, over_cap: true },
    }
    const fetchMock = showApp(over, {
      'POST /api/session': () => new Response(null, { status: 204 }),
    })
    const sheet = await openSheet('Paused: budget')
    expect(
      sheet.getByText("This month's budget is used up. Automatic sessions resume on Dec 1."),
    ).toBeInTheDocument()
    await userEvent.click(sheet.getByRole('button', { name: 'Transcribe now' }))
    expect(sheet.getByText('This will use about 0.8 units beyond your budget.')).toBeInTheDocument()
    await userEvent.click(sheet.getByRole('button', { name: 'Transcribe anyway' }))
    expect(sentJson(fetchMock, 'POST /api/session')).toEqual({ over_budget: true })
  })

  it('says why a start was refused', async () => {
    showApp(WAITING, {
      'POST /api/session': () =>
        apiError(409, 'The account is below its reserve of 10 compute units.'),
    })
    const sheet = await openSheet('5 h waiting')
    await userEvent.click(sheet.getByRole('button', { name: 'Transcribe now' }))
    expect(
      await sheet.findByText('The account is below its reserve of 10 compute units.'),
    ).toBeInTheDocument()
  })

  it('changes the session settings', async () => {
    const fetchMock = showApp(WAITING, {
      'GET /api/settings': () => SETTINGS,
      'PUT /api/settings': () => SETTINGS,
    })
    const sheet = await openSheet('5 h waiting')
    await userEvent.click(sheet.getByRole('button', { name: 'Session settings' }))
    const batch = await sheet.findByRole('spinbutton', { name: /Start when this much is waiting/ })
    expect(batch).toHaveValue(2)
    await userEvent.clear(batch)
    await userEvent.type(batch, '1.5')
    await userEvent.clear(sheet.getByRole('spinbutton', { name: /Monthly budget/ }))
    await userEvent.selectOptions(sheet.getByRole('combobox', { name: /GPU/ }), 'L4')
    await userEvent.click(sheet.getByRole('button', { name: 'Save' }))
    expect(sentJson(fetchMock, 'PUT /api/settings')).toEqual({
      scheduler: {
        min_batch_minutes: 90,
        max_wait_hours: 6,
        idle_grace_minutes: 5,
        gpus: ['L4', 'T4'],
      },
      budget: { units_per_month: null, min_balance: 10 },
    })
    expect(await screen.findByText('Settings saved')).toBeInTheDocument()
  })
})

describe('live events', () => {
  it('moves the episode screen along without polling', async () => {
    const events = serverEvents()
    let detail = episodeDetail(3, { stage: 'transcribe', task: 'pending', ahead_s: 4 * 3600 })
    mockApi({ 'GET /api/feeds': () => [GRIDLOCK], 'GET /api/episodes/3': () => detail })
    window.history.replaceState(null, '', '/e/3')
    renderApp()
    expect(
      await screen.findByText('Waiting for the next session. About 4 h of audio is ahead of it.'),
    ).toBeInTheDocument()

    events.send({ type: 'progress', episode: 3, status: 'running', stage: 'asr', progress: 0.4 })
    expect(await screen.findByText('Transcribing, 40%')).toBeInTheDocument()

    detail = episodeDetail(3, {
      stage: 'transcribe',
      task: 'error',
      error: 'Transcription failed: boom',
    })
    events.send({ type: 'episode', id: 3, feed: 1 })
    expect(await screen.findByText('Transcription failed: boom')).toBeInTheDocument()
  })
})
