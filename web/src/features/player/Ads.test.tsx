import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import type { EpisodeDetail } from '@/api/client'
import { GRIDLOCK, transcribedDetail, TRANSCRIPT } from '@/test/fixtures'
import { audio, metadataLoaded, playTo } from '@/test/media'
import { mockApi } from '@/test/mockApi'
import { renderApp } from '@/test/render'

/** Marcus's two lines (0:09 and 0:12) are a Northwind ad. */
const AD = { id: 7, start: 9, end: 20, sponsor: 'Northwind' }

function openEpisode(detail: EpisodeDetail) {
  mockApi({
    'GET /api/feeds': () => [GRIDLOCK],
    'GET /api/episodes/3': () => detail,
    'GET /api/episodes/3/transcript': () => TRANSCRIPT,
    'GET /api/episodes/3/items': () => [],
    'PUT /api/playback/3': () => new Response(null, { status: 204 }),
  })
  window.history.replaceState(null, '', '/e/3')
  renderApp()
}

function controls() {
  const el = document.querySelector<HTMLElement>('.controls')
  if (!el) throw new Error('no controls')
  return within(el)
}

describe('Summary and chapters found in the transcript', () => {
  it('shows the summary, and says when the chapters are made from the transcript', async () => {
    openEpisode(
      transcribedDetail(3, {
        state: 'extracted',
        summary: 'Dana and Marcus argue about grid storage.',
        chapters: [{ start: 2, title: 'Storage' }],
        chapters_generated: true,
      }),
    )
    expect(await screen.findByText('Dana and Marcus argue about grid storage.')).toBeInTheDocument()
    const chapters = screen.getByRole('region', { name: 'Chapters' })
    expect(within(chapters).getByText(/Found in the transcript/)).toBeInTheDocument()
    expect(within(chapters).getByRole('button', { name: /Storage/ })).toBeInTheDocument()
  })

  it("doesn't flag the feed's own chapters", async () => {
    openEpisode(transcribedDetail(3, { chapters: [{ start: 0, title: 'Cold open' }] }))
    const chapters = await screen.findByRole('region', { name: 'Chapters' })
    expect(within(chapters).queryByText(/Found in the transcript/)).toBeNull()
    expect(screen.queryByText('Summary')).toBeNull()
  })
})

describe('Ads', () => {
  it('bands an ad in the transcript, and skips it only when asked', async () => {
    openEpisode(transcribedDetail(3, { ads: [AD] }))
    const band = (await screen.findByText('Ad: Northwind')).closest<HTMLElement>('.ad-band')
    if (!band) throw new Error('no ad band')
    // The band comes right before the ad's first line, whose gutter is hatched with the next.
    expect(band.nextElementSibling).toHaveAccessibleName(/^Marcus, 0:09/)
    const inAd = [...document.querySelectorAll('.seg.ad')].map((e) => e.getAttribute('aria-label'))
    expect(inAd).toEqual([expect.stringMatching(/^Marcus, 0:09/), expect.stringMatching(/0:12/)])

    // Skip ad in the band plays from the ad's end.
    await userEvent.click(within(band).getByRole('button', { name: 'Skip ad' }))
    metadataLoaded(4320)
    expect(audio().currentTime).toBe(20)
  })

  it('hatches the scrubber and offers Skip ad while one plays', async () => {
    openEpisode(transcribedDetail(3, { ads: [AD] }))
    await userEvent.click(await screen.findByRole('button', { name: /^Dana, 0:02/ }))
    metadataLoaded(4320)
    expect(document.querySelectorAll('.scrubber-ad')).toHaveLength(1)

    playTo(5)
    expect(controls().queryByRole('button', { name: 'Skip ad' })).toBeNull()
    playTo(10)
    // Never skipped by itself.
    expect(audio().currentTime).toBe(10)
    await userEvent.click(await controls().findByRole('button', { name: 'Skip ad' }))
    expect(audio().currentTime).toBe(20)
    playTo(20)
    await waitFor(() => expect(controls().queryByRole('button', { name: 'Skip ad' })).toBeNull())
  })
})
