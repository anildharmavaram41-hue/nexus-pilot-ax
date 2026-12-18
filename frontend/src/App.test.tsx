import {
  describe,
  expect,
  it,
} from 'vitest'

import {
  render,
  screen,
} from '@testing-library/react'

import userEvent from '@testing-library/user-event'

import App from './App'

describe('NexusPilot workspace', () => {
  it('renders the initial workspace without sending requests', () => {
    render(<App />)

    expect(
      screen.getByRole('heading', {
        name: 'What can we accomplish today?',
      }),
    ).toBeInTheDocument()

    expect(
      screen.getByRole('textbox', {
        name: 'Your message',
      }),
    ).toBeEnabled()

    expect(
      screen.getByRole('button', {
        name: 'Send message',
      }),
    ).toBeDisabled()

    expect(fetch).not.toHaveBeenCalled()
  })

  it('switches to dark theme and persists the preference', async () => {
    const user = userEvent.setup()

    const { unmount } = render(<App />)

    await user.click(
      screen.getByRole('button', {
        name: 'Dark theme',
      }),
    )

    expect(
      document.documentElement,
    ).toHaveAttribute('data-theme', 'dark')

    expect(
      localStorage.getItem('nexuspilot-theme'),
    ).toBe('dark')

    unmount()

    render(<App />)

    expect(
      document.documentElement,
    ).toHaveAttribute('data-theme', 'dark')

    expect(
      screen.getByRole('button', {
        name: 'Dark theme',
      }),
    ).toHaveAttribute('aria-pressed', 'true')
  })

  it('enables submission only when a message is available', async () => {
    const user = userEvent.setup()

    render(<App />)

    const composer = screen.getByRole('textbox', {
      name: 'Your message',
    })

    const send = screen.getByRole('button', {
      name: 'Send message',
    })

    await user.type(composer, 'Schedule a meeting')

    expect(send).toBeEnabled()

    await user.clear(composer)

    expect(send).toBeDisabled()

    expect(fetch).not.toHaveBeenCalled()
  })

  it('prepares an event instruction without executing an action', async () => {
    const user = userEvent.setup()

    render(<App />)

    await user.click(
      screen.getByRole('button', {
        name: /plan an event/i,
      }),
    )

    expect(
      screen.getByRole('textbox', {
        name: 'Your message',
      }),
    ).toHaveValue('Schedule a meeting on ')

    expect(fetch).not.toHaveBeenCalled()
  })
})
