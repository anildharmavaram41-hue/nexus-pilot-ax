import {
  describe,
  expect,
  it,
  vi,
} from 'vitest'

import {
  getLatestDocumentVersion,
  refreshDocumentSource,
  uploadDocumentVersion,
  verifySourceRevision,
} from './api'

import type {
  IngestionResponse,
  SourceVersionBinding,
} from './api'

const current: SourceVersionBinding = {
  documentId: 'document-1',
  versionId: 'version-1',
  versionNumber: 1,
  contentSha256: 'a'.repeat(64),
}

const updated: IngestionResponse = {
  document_id: current.documentId,
  version_id: 'version-2',
  version_number: 2,
  content_sha256: 'b'.repeat(64),
  status: 'updated',
}

const unchanged: IngestionResponse = {
  document_id: current.documentId,
  version_id: current.versionId,
  version_number: current.versionNumber,
  content_sha256: current.contentSha256,
  status: 'unchanged',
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

describe('Source revision API contracts', () => {
  it('uploads revised text to the same logical document', async () => {
    mockResponse(updated, 201)

    const content =
      'The interview has moved to January 11, 2027.'

    const file = new File(
      [content],
      'revised-notice.txt',
      { type: 'text/plain' },
    )

    const result = await uploadDocumentVersion(
      current,
      file,
    )

    expect(result).toEqual(updated)

    expect(fetch).toHaveBeenCalledWith(
      '/api/documents/document-1/versions',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ content }),
      }),
    )

    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('uploads revised PDFs to the version endpoint', async () => {
    mockResponse(updated, 201)

    const file = new File(
      ['Synthetic PDF fixture'],
      'revised-notice.pdf',
      { type: 'application/pdf' },
    )

    expect(
      await uploadDocumentVersion(current, file),
    ).toEqual(updated)

    expect(fetch).toHaveBeenCalledWith(
      '/api/documents/document-1/versions/pdf',
      expect.objectContaining({
        method: 'POST',
        body: expect.any(FormData),
      }),
    )
  })

  it('refreshes an existing public source', async () => {
    mockResponse(updated, 201)

    expect(
      await refreshDocumentSource(current),
    ).toEqual(updated)

    expect(fetch).toHaveBeenCalledWith(
      '/api/documents/document-1/refresh',
      { method: 'POST' },
    )
  })

  it('preserves the current version when the source is unchanged', async () => {
    mockResponse(unchanged)

    expect(
      await refreshDocumentSource(current),
    ).toEqual(unchanged)

    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('rejects empty revision files without a network request', async () => {
    const file = new File([], 'empty.txt')

    await expect(
      uploadDocumentVersion(current, file),
    ).rejects.toThrow('empty')

    expect(fetch).not.toHaveBeenCalled()
  })

  it('rejects responses bound to a different document', () => {
    expect(() =>
      verifySourceRevision({
        ...updated,
        document_id: 'different-document',
      }, current),
    ).toThrow('Unexpected source revision binding.')
  })

  it('rejects updates that reuse the old version identifier', () => {
    expect(() =>
      verifySourceRevision({
        ...updated,
        version_id: current.versionId,
      }, current),
    ).toThrow('Unexpected source version.')
  })

  it('requires a status check when versions unexpectedly advance', () => {
    expect(() =>
      verifySourceRevision({
        ...updated,
        version_number: 3,
      }, current),
    ).toThrow('Check the latest source')
  })

  it('rejects inconsistent unchanged responses', () => {
    expect(() =>
      verifySourceRevision({
        ...unchanged,
        content_sha256: 'c'.repeat(64),
      }, current),
    ).toThrow(
      'Inconsistent unchanged source response.',
    )
  })

  it('rejects malformed content fingerprints', () => {
    expect(() =>
      verifySourceRevision({
        ...updated,
        content_sha256: 'invalid-hash',
      }, current),
    ).toThrow('Unexpected source revision binding.')
  })

  it('permits URL metadata revisions with unchanged text', () => {
    const metadataUpdate: IngestionResponse = {
      ...updated,
      content_sha256: current.contentSha256,
    }

    expect(
      verifySourceRevision(
        metadataUpdate,
        current,
      ),
    ).toEqual(metadataUpdate)
  })

  it('retrieves the latest stored source without a mutation', async () => {
    const latest = {
      id: 'version-2',
      document_id: current.documentId,
      version_number: 2,
      content_sha256: updated.content_sha256,
      content: 'Revised interview notice',
      created_at: '2026-12-16T12:00:00Z',
    }

    mockResponse(latest)

    expect(
      await getLatestDocumentVersion(
        current.documentId,
      ),
    ).toEqual(latest)

    expect(fetch).toHaveBeenCalledWith(
      '/api/documents/document-1/versions/latest',
      { cache: 'no-store' },
    )
  })

  it('rejects a latest version belonging to another document', async () => {
    mockResponse({
      id: 'version-2',
      document_id: 'different-document',
      version_number: 2,
      content_sha256: updated.content_sha256,
      content: 'Unexpected source',
    })

    await expect(
      getLatestDocumentVersion(current.documentId),
    ).rejects.toThrow(
      'Unexpected latest source version.',
    )
  })
})
