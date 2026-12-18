import '@testing-library/jest-dom/vitest'

import {
  afterEach,
  beforeEach,
  vi,
} from 'vitest'

import { cleanup } from '@testing-library/react'

beforeEach(() => {
  localStorage.clear()

  vi.stubGlobal(
    'fetch',
    vi.fn().mockRejectedValue(
      new Error(
        'Unexpected network request in frontend test',
      ),
    ),
  )

  vi.stubGlobal(
    'matchMedia',
    vi.fn().mockImplementation(
      (query: string) => ({
        matches: false,
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      }),
    ),
  )

  Object.defineProperty(
    HTMLElement.prototype,
    'scrollIntoView',
    {
      configurable: true,
      value: vi.fn(),
    },
  )
})

afterEach(() => {
  cleanup()
  localStorage.clear()
  delete document.documentElement.dataset.theme
  vi.unstubAllGlobals()
})
