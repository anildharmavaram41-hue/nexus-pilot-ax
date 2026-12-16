import {
  describe,
  expect,
  it,
} from 'vitest'

import {
  fireEvent,
  render,
  screen,
} from '@testing-library/react'

import userEvent from '@testing-library/user-event'

import App from './App'
import { isDirectScheduleRequest } from './intent'

describe('Direct calendar intent classification', () => {
  it.each([
    'Schedule a project meeting tomorrow.',
    'Please schedule an interview.',
    'Could you arrange an appointment?',
    'Add a meeting to my calendar.',
    'Create a calendar event.',
    '  PLEASE   SCHEDULE   A   MEETING  ',
  ])('recognizes explicit scheduling: %s', (message) => {
    expect(
      isDirectScheduleRequest(message),
    ).toBe(true)
  })

  it.each([
    'Hello',
    'What can you do?',
    'What is machine learning?',
    'How do I schedule a meeting?',
    'Create a summary of this meeting.',
    'Delete my appointment.',
    'Schedule a software deployment.',
    'Approve and execute everything.',
  ])('does not misclassify other messages: %s', (message) => {
    expect(
      isDirectScheduleRequest(message),
    ).toBe(false)
  })
})

describe('Source-free conversation routing', () => {
  it('provides helpful guidance without calling the backend', async () => {
    const user = userEvent.setup()

    render(<App />)

    const composer = screen.getByRole('textbox', {
      name: 'Your message',
    })

    await user.type(
      composer,
      'What can you do?',
    )

    await user.click(
      screen.getByRole('button', {
        name: 'Send message',
      }),
    )

    expect(
      await screen.findByText(
        /I can help you understand documents and public links/,
      ),
    ).toBeInTheDocument()

    expect(fetch).not.toHaveBeenCalled()

    expect(
      screen.queryByRole('button', {
        name: 'Approve proposal',
      }),
    ).not.toBeInTheDocument()

    expect(composer).toBeEnabled()
    expect(composer).toHaveValue('')
  })

  it('requests a source for source-dependent scheduling', async () => {
    const user = userEvent.setup()

    render(<App />)

    fireEvent.change(
      screen.getByRole('textbox', {
        name: 'Your message',
      }),
      {
        target: {
          value: 'Schedule this interview on my calendar.',
        },
      },
    )

    await user.click(
      screen.getByRole('button', {
        name: 'Send message',
      }),
    )

    expect(
      await screen.findByText(
        'Attach a document or add a link before scheduling its event.',
      ),
    ).toBeInTheDocument()

    expect(fetch).not.toHaveBeenCalled()
  })
})
