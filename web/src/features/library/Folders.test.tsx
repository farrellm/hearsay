import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import type { FeedPreview, FolderBrowse } from '@/api/client'
import { episodeDetail, GRIDLOCK, gridlockDetail } from '@/test/fixtures'
import { apiError, mockApi, sentJson } from '@/test/mockApi'
import { renderApp } from '@/test/render'

const ROOTS: FolderBrowse = {
  path: null,
  name: null,
  parents: [],
  folders: [{ name: 'Audio', path: '/srv/Audio', files: 5 }],
  files: 0,
}

const AUDIO: FolderBrowse = {
  path: '/srv/Audio',
  name: 'Audio',
  parents: [],
  folders: [
    { name: 'Empty', path: '/srv/Audio/Empty', files: 0 },
    { name: 'Lectures', path: '/srv/Audio/Lectures', files: 3 },
  ],
  files: 3,
}

const FOLDERS: Record<string, FolderBrowse> = {
  '': ROOTS,
  '/srv/Audio': AUDIO,
  '/srv/Audio/Lectures': {
    path: '/srv/Audio/Lectures',
    name: 'Lectures',
    parents: [{ name: 'Audio', path: '/srv/Audio' }],
    folders: [],
    files: 3,
  },
  '/srv/Audio/Empty': {
    path: '/srv/Audio/Empty',
    name: 'Empty',
    parents: [{ name: 'Audio', path: '/srv/Audio' }],
    folders: [],
    files: 0,
  },
}

const LECTURES: FeedPreview = {
  url: 'file:///srv/Audio/Lectures',
  title: 'Physics 101',
  author: 'Dr. Ada',
  image: null,
  feed_id: null,
  durations: [3600, 3600, 3600],
  folder: '/srv/Audio/Lectures',
}

const LECTURES_FEED = gridlockDetail({
  id: 1,
  url: 'file:///srv/Audio/Lectures',
  title: 'Physics 101',
  source: 'folder',
  episode_order: 'name',
})

function browse(_init?: RequestInit, url?: URL) {
  return FOLDERS[url?.searchParams.get('path') ?? ''] ?? apiError(422, 'There’s no folder there.')
}

async function openPicker() {
  renderApp()
  await userEvent.click(await screen.findByRole('button', { name: '+ Add a show' }))
  const sheet = screen.getByRole('dialog', { name: 'Add a show' })
  await userEvent.click(
    within(sheet).getByRole('button', { name: 'Or add a folder on the server' }),
  )
  return sheet
}

describe('Folder shows', () => {
  it('adds a folder picked on the server, all of it by default', async () => {
    const fetchMock = mockApi({
      'GET /api/feeds': () => [GRIDLOCK],
      'GET /api/folders': browse,
      'POST /api/feeds/preview': () => LECTURES,
      'POST /api/feeds': () => LECTURES_FEED.feed,
    })
    const sheet = await openPicker()

    await userEvent.click(await within(sheet).findByRole('button', { name: 'Audio, 5 files' }))
    expect(await within(sheet).findByRole('button', { name: 'Lectures, 3 files' })).toBeVisible()
    await userEvent.click(within(sheet).getByRole('button', { name: /Lectures/ }))
    const crumbs = await within(sheet).findByRole('navigation', { name: 'Where you are' })
    expect(crumbs).toHaveTextContent('Shared folders › Audio › Lectures')

    await userEvent.click(within(sheet).getByRole('button', { name: 'Use this folder' }))
    expect(await within(sheet).findByRole('heading', { name: 'Physics 101' })).toBeVisible()
    expect(sheet).toHaveTextContent('Dr. Ada, 3 files')
    expect(sentJson(fetchMock, 'POST /api/feeds/preview')).toEqual({
      folder: '/srv/Audio/Lectures',
    })
    expect(within(sheet).getByLabelText('Episodes to transcribe')).toHaveTextContent('3')
    expect(sheet).toHaveTextContent('All−3+files')
    await userEvent.click(within(sheet).getByRole('button', { name: 'Fewer' }))
    expect(sheet).toHaveTextContent('The first−2+files')

    await userEvent.click(within(sheet).getByRole('button', { name: 'Add this folder' }))
    expect(await screen.findByRole('status')).toHaveTextContent('Added Physics 101')
    expect(sentJson(fetchMock, 'POST /api/feeds')).toEqual({
      folder: '/srv/Audio/Lectures',
      policy: 'auto',
      backfill_n: 2,
    })
  })

  it('says when no folders are shared, or a folder holds no audio', async () => {
    mockApi({
      'GET /api/feeds': () => [GRIDLOCK],
      'GET /api/folders': () =>
        apiError(
          422,
          'No folders are shared yet. Add [folders] roots to hearsay.toml on the server.',
        ),
    })
    const sheet = await openPicker()
    expect(await within(sheet).findByRole('alert')).toHaveTextContent('No folders are shared yet.')
  })

  it('has nothing to add in an empty folder, and knows a folder already added', async () => {
    mockApi({
      'GET /api/feeds': () => [GRIDLOCK],
      'GET /api/folders': browse,
      'POST /api/feeds/preview': () => ({ ...LECTURES, feed_id: 1 }),
      'GET /api/feeds/1': () => LECTURES_FEED,
    })
    const sheet = await openPicker()
    await userEvent.click(await within(sheet).findByRole('button', { name: /Audio/ }))
    await userEvent.click(await within(sheet).findByRole('button', { name: /Empty/ }))
    expect(await within(sheet).findByText('There are no audio files in Empty.')).toBeVisible()
    expect(within(sheet).queryByRole('button', { name: 'Use this folder' })).toBeNull()

    await userEvent.click(within(sheet).getByRole('button', { name: 'Audio' }))
    await userEvent.click(await within(sheet).findByRole('button', { name: /Lectures/ }))
    await userEvent.click(await within(sheet).findByRole('button', { name: 'Use this folder' }))
    expect(await within(sheet).findByText('You already have Physics 101.')).toBeVisible()
    await userEvent.click(within(sheet).getByRole('button', { name: 'Open Physics 101' }))
    expect(await screen.findByText('Folder · Lectures')).toBeVisible()
  })

  it("shows a folder show's folder, rescans it, and orders its episodes", async () => {
    const fetchMock = mockApi({
      'GET /api/feeds': () => [{ ...GRIDLOCK, title: 'Physics 101', source: 'folder' }],
      'GET /api/feeds/1': () => LECTURES_FEED,
      'POST /api/feeds/1/refresh': () => LECTURES_FEED.feed,
      'PATCH /api/feeds/1': () => ({ ...LECTURES_FEED.feed, episode_order: 'date' }),
    })
    renderApp()
    await userEvent.click(await screen.findByRole('button', { name: /Physics 101/ }))
    expect(await screen.findByText('Folder · Lectures')).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: 'Rescan' }))
    expect(fetchMock).toHaveBeenCalledWith('/api/feeds/1/refresh', expect.anything())

    await userEvent.click(screen.getByRole('button', { name: 'Show settings' }))
    const sheet = screen.getByRole('dialog', { name: 'Show settings' })
    expect(within(sheet).getByLabelText('By name, first to last')).toBeChecked()
    expect(sheet).toHaveTextContent('After that it plays from the folder.')
    await userEvent.click(within(sheet).getByLabelText('By date, newest first'))
    expect(sentJson(fetchMock, 'PATCH /api/feeds/1')).toEqual({ episode_order: 'date' })
  })

  it('plays from the folder, or says the file is gone', async () => {
    let gone = false
    mockApi({
      'GET /api/feeds': () => [GRIDLOCK],
      'GET /api/episodes/3': () =>
        episodeDetail(3, { source: 'folder', downloaded: false, file_gone: gone }),
    })
    window.history.replaceState(null, '', '/e/3')
    const { client } = renderApp()
    expect(await screen.findByText(/Plays from the folder/)).toBeVisible()
    expect(screen.getByRole('button', { name: 'Play' })).toBeVisible()

    gone = true
    await client.invalidateQueries({ queryKey: ['episodes', 3] })
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'This file is no longer in the folder.',
    )
    expect(screen.queryByRole('button', { name: 'Play' })).toBeNull()
  })
})
