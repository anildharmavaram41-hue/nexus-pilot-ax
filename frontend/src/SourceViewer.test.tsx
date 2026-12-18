import {
  describe,
  expect,
  it,
  vi,
} from 'vitest'

import {
  render,
  screen,
} from '@testing-library/react'

import userEvent from '@testing-library/user-event'

import SourceViewer from './SourceViewer'

const source = {
  documentId: 'document-1',
  versionId: 'version-1',
  versionNumber: 1,
  contentSha256: 'a'.repeat(64),
  name: 'interview-notice.txt',
}

const original = {
  id: source.versionId,
  document_id: source.documentId,
  version_number: source.versionNumber,
  content_sha256: source.contentSha256,
  content: 'Interview on January 25, 2027.',
  created_at: '2026-12-16T12:00:00Z',
}

const revisedSource = {
  ...source,
  versionId: 'version-2',
  versionNumber: 2,
  contentSha256: 'b'.repeat(64),
}

const revised = {
  ...original,
  id: revisedSource.versionId,
  version_number: revisedSource.versionNumber,
  content_sha256: revisedSource.contentSha256,
  content: 'Interview on January 28, 2027.',
}

function mockResponse(
  body: unknown,
  status = 200,
) {
  vi.mocked(fetch).mockResolvedValueOnce(
    new Response(JSON.stringify(body), {
      status,
      headers: {
        'Content-Type': 'application/json',
      },
    }),
  )
}

describe('Version-bound source inspection', () => {
  it('does not retrieve source content until requested', () => {
    render(<SourceViewer source={source} />)

    expect(
      screen.getByRole('button', {
        name: 'View source',
      }),
    ).toBeEnabled()

    expect(fetch).not.toHaveBeenCalled()

    expect(
      screen.queryByLabelText('Document content'),
    ).not.toBeInTheDocument()
  })

  it('retrieves the exact selected source version', async () => {
    const user = userEvent.setup()

    mockResponse(original)

    render(<SourceViewer source={source} />)

    await user.click(
      screen.getByRole('button', {
        name: 'View source',
      }),
    )

    expect(
      await screen.findByLabelText('Document content'),
    ).toHaveTextContent(original.content)

    expect(
      screen.getByText('Stored source integrity checked'),
    ).toBeInTheDocument()

    expect(fetch).toHaveBeenCalledWith(
      '/api/documents/document-1/versions/version-1',
      { cache: 'no-store' },
    )

    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it.each([
    { id: 'different-version' },
    { document_id: 'different-document' },
    { version_number: 2 },
    { content_sha256: 'c'.repeat(64) },
  ])('rejects inconsistent source binding: %j', async (override) => {
    const user = userEvent.setup()

    mockResponse({
      ...original,
      ...override,
    })

    render(<SourceViewer source={source} />)

    await user.click(
      screen.getByRole('button', {
        name: 'View source',
      }),
    )

    expect(
      await screen.findByRole('alert'),
    ).toHaveTextContent(
      'Retrieved content does not match the selected source version.',
    )

    expect(
      screen.queryByLabelText('Document content'),
    ).not.toBeInTheDocument()

    expect(
      screen.queryByText('Stored source integrity checked'),
    ).not.toBeInTheDocument()
  })

  it('preserves backend integrity errors', async () => {
    const user = userEvent.setup()

    mockResponse({
      detail: 'Stored source integrity check failed',
    }, 409)

    render(<SourceViewer source={source} />)

    await user.click(
      screen.getByRole('button', {
        name: 'View source',
      }),
    )

    expect(
      await screen.findByRole('alert'),
    ).toHaveTextContent(
      'Stored source integrity check failed',
    )

    expect(
      screen.queryByLabelText('Document content'),
    ).not.toBeInTheDocument()
  })

  it('permits an explicit read-only retry after failure', async () => {
    const user = userEvent.setup()

    vi.mocked(fetch).mockRejectedValueOnce(
      new Error('Connection lost'),
    )

    render(<SourceViewer source={source} />)

    await user.click(
      screen.getByRole('button', {
        name: 'View source',
      }),
    )

    await screen.findByRole('alert')

    expect(fetch).toHaveBeenCalledTimes(1)

    mockResponse(original)

    await user.click(
      screen.getByRole('button', {
        name: 'Retry source retrieval',
      }),
    )

    expect(
      await screen.findByLabelText('Document content'),
    ).toHaveTextContent(original.content)

    expect(fetch).toHaveBeenCalledTimes(2)

    for (const [, options] of vi.mocked(fetch).mock.calls) {
      expect(options?.method ?? 'GET').toBe('GET')
    }
  })

  it('renders untrusted document markup as plain text', async () => {
    const user = userEvent.setup()

    const content = '<strong>Untrusted document text</strong>'

    mockResponse({
      ...original,
      content,
    })

    render(<SourceViewer source={source} />)

    await user.click(
      screen.getByRole('button', {
        name: 'View source',
      }),
    )

    const displayed =
      await screen.findByLabelText('Document content')

    expect(displayed.textContent).toBe(content)
    expect(displayed.querySelector('strong')).toBeNull()
  })

  it('closes the source viewer without another request', async () => {
    const user = userEvent.setup()

    mockResponse(original)

    render(<SourceViewer source={source} />)

    await user.click(
      screen.getByRole('button', {
        name: 'View source',
      }),
    )

    await screen.findByLabelText('Document content')

    await user.click(
      screen.getByRole('button', {
        name: 'Close source',
      }),
    )

    expect(
      screen.queryByLabelText('Document content'),
    ).not.toBeInTheDocument()

    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('resets the viewer when its version-specific key changes', async () => {
    const user = userEvent.setup()

    mockResponse(original)

    const { rerender } = render(
      <SourceViewer
        key={source.versionId}
        source={source}
      />,
    )

    await user.click(
      screen.getByRole('button', {
        name: 'View source',
      }),
    )

    expect(
      await screen.findByLabelText('Document content'),
    ).toHaveTextContent(original.content)

    rerender(
      <SourceViewer
        key={revisedSource.versionId}
        source={revisedSource}
      />,
    )

    expect(
      screen.queryByLabelText('Document content'),
    ).not.toBeInTheDocument()

    mockResponse(revised)

    await user.click(
      screen.getByRole('button', {
        name: 'View source',
      }),
    )

    expect(
      await screen.findByLabelText('Document content'),
    ).toHaveTextContent(revised.content)

    expect(fetch).toHaveBeenLastCalledWith(
      '/api/documents/document-1/versions/version-2',
      { cache: 'no-store' },
    )
  })

  it('prevents retrieval while the viewer is disabled', () => {
    render(
      <SourceViewer
        source={source}
        disabled
      />,
    )

    expect(
      screen.getByRole('button', {
        name: 'View source',
      }),
    ).toBeDisabled()

    expect(fetch).not.toHaveBeenCalled()
  })
})
