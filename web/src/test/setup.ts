import '@testing-library/jest-dom/vitest'

import { cleanup } from '@testing-library/react'
import { afterEach, beforeEach, vi } from 'vitest'

import { installPointerStubs } from './gestures'
import { installMediaStubs } from './media'
import { FakeEventSource } from './mockApi'

beforeEach(() => {
  vi.stubGlobal('EventSource', FakeEventSource)
  installMediaStubs()
  installPointerStubs()
  // jsdom doesn't scroll; the transcript's follow-along calls this.
  vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined)
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  localStorage.clear()
  window.history.replaceState(null, '', '/')
})
