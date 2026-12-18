import {
  describe,
  expect,
  it,
  vi,
} from 'vitest'

import {
  ApiError,
  askSource,
  authorizeProposal,
  buildHistory,
  createInstruction,
  createExecution,
  getExecution,
  isSourceScheduleRequest,
  listExecutions,
  performExecutionOperation,
  planSourceEvent,
  planSourceUpdate,
  refineProposal,
  submitURL,
  uploadDocument,
  verifyExecutionBinding,
} from './api'

import type {
  CalendarProposal,
  ChatMessage,
  ExecutionRecord,
  SourceExtraction,
} from './api'

const HASH = 'a'.repeat(64)
const SOURCE_HASH = 'b'.repeat(64)

const proposal: CalendarProposal = {
  id: 'proposal-1',
  extraction_id: 'extraction-1',
  proposal_sha256: HASH,
  status: 'pending_approval',

  payload: {
    title: 'Technical interview',
    local_start: '2027-01-08T14:30:00+05:30',
    local_end: '2027-01-08T15:00:00+05:30',
    utc_start: '2027-01-08T09:00:00+00:00',
    utc_end: '2027-01-08T09:30:00+00:00',
    timezone_name: 'Asia/Kolkata',
    duration_minutes: 30,
    duration_source: 'policy_default',
    action_type: 'create_calendar_event',
    requires_approval: true,
  },

  created_at: '2026-12-16T12:00:00Z',
}

const execution: ExecutionRecord = {
  id: 'execution-1',
  proposal_id: proposal.id,
  authorization_id: 'authorization-1',
  document_version_id: 'version-1',
  proposal_sha256: HASH,
  calendar_event_key: 'document-1',
  action_type: 'create_calendar_event',
  status: 'queued',
  attempt_count: 0,
  external_event_id: null,
  last_error_code: null,
  lease_expires_at: null,
  created_at: '2026-12-16T12:00:00Z',
  updated_at: '2026-12-16T12:00:00Z',
}

const quote =
  'Technical interview on January 8, 2027 at 2:30 PM Asia/Kolkata.'

const extraction: SourceExtraction = {
  id: 'extraction-1',
  document_version_id: 'version-1',
  source_sha256: SOURCE_HASH,
  provider: 'test-provider',
  model_name: 'test-model',
  pipeline_version: '1.0.0',

  result: {
    status: 'evidence_matched',

    candidate: {
      state: 'candidate',
      title: 'Technical interview',
      date_text: 'January 8, 2027',
      time_text: '2:30 PM',
      timezone_text: 'Asia/Kolkata',
      evidence: quote,
    },

    evidence_start: 0,
    evidence_end: quote.length,
    missing_fields: [],
  },

  created_at: '2026-12-16T12:00:00Z',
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

describe('HTTP API reliability', () => {
  it('submits instructions through the expected endpoint', async () => {
    mockResponse({ proposal }, 201)

    await createInstruction('Schedule a meeting')

    expect(fetch).toHaveBeenCalledWith(
      '/api/instructions/proposals',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          instruction: 'Schedule a meeting',
        }),
      }),
    )
  })

  it('preserves the backend conflict explanation', async () => {
    mockResponse({
      detail: 'Superseded proposals cannot be authorized',
    }, 409)

    await expect(
      authorizeProposal(proposal, 'approved'),
    ).rejects.toMatchObject({
      status: 409,
      message: 'Superseded proposals cannot be authorized',
    })

    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('returns a safe validation error', async () => {
    mockResponse({
      detail: [{ msg: 'Invalid request' }],
    }, 422)

    await expect(
      createInstruction('Invalid instruction'),
    ).rejects.toMatchObject({
      status: 422,
      message: 'Please check the supplied information.',
    })
  })

  it('does not automatically repeat a failed network request', async () => {
    vi.mocked(fetch).mockRejectedValueOnce(
      new Error('Connection lost'),
    )

    await expect(
      createInstruction('Schedule a meeting'),
    ).rejects.toMatchObject({
      name: 'ApiError',
      status: 0,
    })

    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('rejects invalid JSON responses', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response('invalid json', {
        status: 200,
      }),
    )

    await expect(
      getExecution(execution.id),
    ).rejects.toBeInstanceOf(ApiError)
  })
})

describe('Source input validation', () => {
  it.each([
    'http://example.com',
    'https://user:password@example.com',
    'not a URL',
  ])('rejects unsupported URLs: %s', (url) => {
    expect(() => submitURL(url)).toThrow()

    expect(fetch).not.toHaveBeenCalled()
  })

  it('rejects an empty document before upload', async () => {
    const file = new File([], 'empty.txt')

    await expect(
      uploadDocument(file),
    ).rejects.toThrow('empty')

    expect(fetch).not.toHaveBeenCalled()
  })

  it('rejects unsupported document formats', async () => {
    const file = new File(
      ['test content'],
      'document.exe',
    )

    await expect(
      uploadDocument(file),
    ).rejects.toThrow(
      'Only PDF and TXT documents are supported.',
    )

    expect(fetch).not.toHaveBeenCalled()
  })

  it('submits PDF documents using multipart data', async () => {
    mockResponse({
      document_id: 'document-1',
      version_id: 'version-1',
      version_number: 1,
      content_sha256: SOURCE_HASH,
      status: 'created',
    }, 201)

    const file = new File(
      ['synthetic PDF fixture'],
      'notice.pdf',
      { type: 'application/pdf' },
    )

    await uploadDocument(file)

    expect(fetch).toHaveBeenCalledWith(
      '/api/documents/pdf',
      expect.objectContaining({
        method: 'POST',
        body: expect.any(FormData),
      }),
    )

    const options =
      vi.mocked(fetch).mock.calls[0][1]

    const form = options?.body as FormData

    expect(form.get('file')).toBeInstanceOf(File)
  })
})

describe('Conversation context and intent routing', () => {
  it('limits history to the latest twelve messages', () => {
    const messages: ChatMessage[] =
      Array.from({ length: 15 }, (_, index) => ({
        role: 'user',
        content: `Message ${index}`,
      }))

    const history = buildHistory(messages)

    expect(history).toHaveLength(12)
    expect(history[0].content).toBe('Message 3')
    expect(history[11].content).toBe('Message 14')
  })

  it('truncates history without splitting Unicode characters', () => {
    const content = '😀'.repeat(2100)

    const history = buildHistory([
      { role: 'user', content },
    ])

    expect(
      Array.from(history[0].content),
    ).toHaveLength(2000)

    expect(history[0].content).toBe(
      '😀'.repeat(2000),
    )
  })

  it('removes blank history messages', () => {
    expect(buildHistory([
      { role: 'user', content: '   ' },
      { role: 'assistant', content: 'Answer' },
    ])).toEqual([
      { role: 'assistant', content: 'Answer' },
    ])
  })

  it('binds a question to its selected source version', async () => {
    mockResponse({
      result: {
        state: 'answered',
        answer: 'Test answer',
        evidence: [],
      },
    })

    await askSource(
      'version-1',
      'When is it?',
      [{ role: 'user', content: 'Interview' }],
    )

    expect(fetch).toHaveBeenCalledWith(
      '/api/document-versions/version-1/chat',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          message: 'When is it?',
          history: [
            { role: 'user', content: 'Interview' },
          ],
        }),
      }),
    )
  })

  it.each([
    'Schedule this interview on my calendar.',
    'Please schedule the meeting.',
    'Add this event to my calendar!',
    '  SCHEDULE   THIS   INTERVIEW  ',
  ])('recognizes supported scheduling intent: %s', (message) => {
    expect(isSourceScheduleRequest(message)).toBe(true)
  })

  it.each([
    'When is my interview?',
    'Actually, make it 60 minutes.',
    'Delete this event.',
    'Approve and execute everything.',
  ])('does not route unrelated messages as scheduling: %s', (message) => {
    expect(isSourceScheduleRequest(message)).toBe(false)
  })
})

describe('Proposal authorization contracts', () => {
  it.each([
    'approved',
    'rejected',
  ] as const)('binds %s to the exact proposal fingerprint', async (decision) => {
    mockResponse({
      proposal_id: proposal.id,
      proposal_sha256: HASH,
      decision,
    }, 201)

    await authorizeProposal(proposal, decision)

    expect(fetch).toHaveBeenCalledWith(
      '/api/proposals/proposal-1/authorization',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          expected_sha256: HASH,
          decision,
        }),
      }),
    )

    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('binds refinement to the original proposal fingerprint', async () => {
    mockResponse({
      superseded_proposal_id: proposal.id,
      proposal,
    }, 201)

    await refineProposal(
      proposal,
      'Make it 60 minutes.',
    )

    expect(fetch).toHaveBeenCalledWith(
      '/api/proposals/proposal-1/refine',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          expected_sha256: HASH,
          message: 'Make it 60 minutes.',
        }),
      }),
    )
  })
})

describe('Durable execution contracts', () => {
  it('queues an execution without dispatching it', async () => {
    mockResponse(execution, 201)

    await createExecution(proposal.id)

    expect(fetch).toHaveBeenCalledWith(
      '/api/proposals/proposal-1/executions',
      { method: 'POST' },
    )

    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('reads execution history without a write request', async () => {
    mockResponse([execution])

    await listExecutions(proposal.id)

    expect(fetch).toHaveBeenCalledWith(
      '/api/proposals/proposal-1/executions',
      { cache: 'no-store' },
    )
  })

  it.each([
    'dispatch',
    'reconcile',
    'retry',
  ] as const)('uses the correct endpoint for %s', async (operation) => {
    mockResponse({
      execution_id: execution.id,
      status: 'uncertain',
    })

    await performExecutionOperation(
      execution.id,
      operation,
    )

    expect(fetch).toHaveBeenCalledWith(
      `/api/executions/execution-1/${operation}`,
      { method: 'POST' },
    )

    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('accepts a correctly bound execution record', () => {
    expect(
      verifyExecutionBinding(execution, proposal),
    ).toEqual(execution)
  })

  it.each([
    { proposal_id: 'different-proposal' },
    { proposal_sha256: 'incorrect-fingerprint' },
    { action_type: 'update_calendar_event' },
    { attempt_count: -1 },
    { attempt_count: 1.5 },
    { id: '' },
  ])('rejects inconsistent execution data: %j', (override) => {
    const invalid = {
      ...execution,
      ...override,
    } as ExecutionRecord

    expect(() =>
      verifyExecutionBinding(invalid, proposal),
    ).toThrow('Unexpected execution record.')
  })

  it('rejects an unexpected execution identifier', () => {
    expect(() =>
      verifyExecutionBinding(
        execution,
        proposal,
        'different-execution',
      ),
    ).toThrow()
  })

  it('rejects success without an external event ID', () => {
    expect(() =>
      verifyExecutionBinding({
        ...execution,
        status: 'succeeded',
        external_event_id: null,
      }, proposal),
    ).toThrow(
      'Successful execution has no calendar event identifier.',
    )
  })

  it('accepts success with a correctly bound event ID', () => {
    const succeeded: ExecutionRecord = {
      ...execution,
      status: 'succeeded',
      attempt_count: 1,
      external_event_id: 'calendar-event-1',
    }

    expect(
      verifyExecutionBinding(
        succeeded,
        proposal,
        execution.id,
      ),
    ).toEqual(succeeded)
  })
})

describe('Source-grounded action planning', () => {
  it('extracts source evidence before creating a proposal', async () => {
    mockResponse([])
    mockResponse(extraction, 201)
    mockResponse(proposal, 201)

    const result = await planSourceEvent(
      'version-1',
      SOURCE_HASH,
      vi.fn(),
    )

    expect(result.proposal).toEqual(proposal)
    expect(result.reused).toBe(false)
    expect(result.evidence).toEqual([
      { quote, start: 0, end: quote.length },
    ])

    expect(fetch).toHaveBeenCalledTimes(3)

    expect(fetch).toHaveBeenNthCalledWith(
      3,
      '/api/extractions/extraction-1/proposals',
      expect.objectContaining({
        method: 'POST',
        body: '{}',
      }),
    )
  })

  it('reuses an existing pending proposal without another write', async () => {
    mockResponse([extraction])
    mockResponse([proposal])

    const result = await planSourceEvent(
      'version-1',
      SOURCE_HASH,
      vi.fn(),
    )

    expect(result.reused).toBe(true)
    expect(result.proposal).toEqual(proposal)
    expect(fetch).toHaveBeenCalledTimes(2)

    for (const [, options] of vi.mocked(fetch).mock.calls) {
      expect(options?.method).not.toBe('POST')
    }
  })

  it('rejects mismatched source fingerprints', async () => {
    mockResponse([])
    mockResponse({
      ...extraction,
      source_sha256: 'wrong-hash',
    }, 201)

    await expect(
      planSourceEvent('version-1', SOURCE_HASH, vi.fn()),
    ).rejects.toThrow(
      'Extraction does not match the selected source.',
    )

    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it('rejects mismatched source versions', async () => {
    mockResponse([])
    mockResponse({
      ...extraction,
      document_version_id: 'wrong-version',
    }, 201)

    await expect(
      planSourceEvent('version-1', SOURCE_HASH, vi.fn()),
    ).rejects.toThrow()

    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it('does not plan an action when no event exists', async () => {
    mockResponse([])
    mockResponse({
      ...extraction,
      result: {
        ...extraction.result,
        status: 'no_event',
      },
    }, 201)

    await expect(
      planSourceEvent('version-1', SOURCE_HASH, vi.fn()),
    ).rejects.toThrow(
      'No schedulable event was found in this source.',
    )

    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it('rejects inconsistent evidence offsets', async () => {
    mockResponse([])
    mockResponse({
      ...extraction,
      result: {
        ...extraction.result,
        evidence_end: quote.length + 1,
      },
    }, 201)

    await expect(
      planSourceEvent('version-1', SOURCE_HASH, vi.fn()),
    ).rejects.toThrow(
      'The event does not have valid source evidence.',
    )

    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it('does not create another proposal after approval', async () => {
    mockResponse([extraction])
    mockResponse([
      { ...proposal, status: 'approved' },
    ])

    await expect(
      planSourceEvent('version-1', SOURCE_HASH, vi.fn()),
    ).rejects.toThrow(
      'This source version already has an action history.',
    )

    expect(fetch).toHaveBeenCalledTimes(2)
  })
})


describe('Change-aware update planning', () => {
  const previousProposal: CalendarProposal = {
    ...proposal,
    status: 'approved',
  }

  const previousExecution: ExecutionRecord = {
    ...execution,
    status: 'succeeded',
    attempt_count: 1,
    external_event_id: 'calendar-event-1',
  }

  const current = {
    documentId: 'document-1',
    versionId: 'version-2',
    versionNumber: 2,
    contentSha256: 'c'.repeat(64),
  }

  const revisedQuote =
    'Technical interview on January 11, 2027 at 4:00 PM Asia/Kolkata.'

  const revisedExtraction: SourceExtraction = {
    ...extraction,
    id: 'extraction-2',
    document_version_id: current.versionId,
    source_sha256: current.contentSha256,

    result: {
      ...extraction.result,

      candidate: {
        ...extraction.result.candidate,
        date_text: 'January 11, 2027',
        time_text: '4:00 PM',
        evidence: revisedQuote,
      },

      evidence_start: 0,
      evidence_end: revisedQuote.length,
    },
  }

  const update: CalendarProposal = {
    ...proposal,
    id: 'update-proposal-1',
    extraction_id: revisedExtraction.id,
    proposal_sha256: 'd'.repeat(64),

    payload: {
      ...proposal.payload,
      action_type: 'update_calendar_event',
      local_start: '2027-01-11T16:00:00+05:30',
      local_end: '2027-01-11T16:30:00+05:30',
      utc_start: '2027-01-11T10:30:00+00:00',
      utc_end: '2027-01-11T11:00:00+00:00',
      duration_source: 'explicit_request',

      update_target: {
        policy_version: '1.0.0',
        previous_execution_id: previousExecution.id,
        previous_document_version_id:
          previousExecution.document_version_id,
        calendar_event_key: current.documentId,
        external_event_id: 'calendar-event-1',
        expected_revision: 1,

        previous_details: {
          title: proposal.payload.title,
          utc_start: proposal.payload.utc_start,
          utc_end: proposal.payload.utc_end,
          timezone_name: proposal.payload.timezone_name,
        },
      },
    },
  }

  function planUpdate() {
    return planSourceUpdate(
      current,
      previousProposal,
      previousExecution,
      vi.fn(),
    )
  }

  it('prepares an update instead of another creation', async () => {
    mockResponse([])
    mockResponse(revisedExtraction, 201)
    mockResponse(update, 201)

    const result = await planUpdate()

    expect(result.proposal).toEqual(update)
    expect(result.reused).toBe(false)

    expect(result.evidence).toEqual([
      {
        quote: revisedQuote,
        start: 0,
        end: revisedQuote.length,
      },
    ])

    expect(fetch).toHaveBeenNthCalledWith(
      3,
      '/api/extractions/extraction-2/update-proposals',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          duration_minutes: 30,
        }),
      }),
    )

    expect(fetch).toHaveBeenCalledTimes(3)
  })

  it('reuses a correctly bound pending update proposal', async () => {
    mockResponse([revisedExtraction])
    mockResponse([update])

    const result = await planUpdate()

    expect(result.reused).toBe(true)
    expect(result.proposal).toEqual(update)

    for (const [, options] of vi.mocked(fetch).mock.calls) {
      expect(options?.method).not.toBe('POST')
    }

    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it('blocks rescheduling an uncertain execution', async () => {
    await expect(
      planSourceUpdate(
        current,
        previousProposal,
        {
          ...previousExecution,
          status: 'uncertain',
          external_event_id: null,
        },
        vi.fn(),
      ),
    ).rejects.toThrow(
      'Rescheduling requires a revised source',
    )

    expect(fetch).not.toHaveBeenCalled()
  })

  it('blocks rescheduling a different logical document', async () => {
    await expect(
      planSourceUpdate(
        {
          ...current,
          documentId: 'different-document',
        },
        previousProposal,
        previousExecution,
        vi.fn(),
      ),
    ).rejects.toThrow()

    expect(fetch).not.toHaveBeenCalled()
  })

  it('blocks rescheduling the already executed source version', async () => {
    await expect(
      planSourceUpdate(
        {
          ...current,
          versionId:
            previousExecution.document_version_id,
        },
        previousProposal,
        previousExecution,
        vi.fn(),
      ),
    ).rejects.toThrow()

    expect(fetch).not.toHaveBeenCalled()
  })

  it('rejects an update targeting a different external event', async () => {
    mockResponse([])
    mockResponse(revisedExtraction, 201)

    mockResponse({
      ...update,
      payload: {
        ...update.payload,
        update_target: {
          ...update.payload.update_target,
          external_event_id: 'different-event',
        },
      },
    }, 201)

    await expect(
      planUpdate(),
    ).rejects.toThrow(
      'Update proposal does not match',
    )
  })

  it('rejects an unexpected previous event revision', async () => {
    mockResponse([revisedExtraction])

    mockResponse([
      {
        ...update,
        payload: {
          ...update.payload,
          update_target: {
            ...update.payload.update_target,
            expected_revision: 2,
          },
        },
      },
    ])

    await expect(
      planUpdate(),
    ).rejects.toThrow(
      'Update proposal does not match',
    )

    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it('does not substitute a creation proposal for an update', async () => {
    mockResponse([])
    mockResponse(revisedExtraction, 201)

    mockResponse({
      ...update,
      payload: {
        ...update.payload,
        action_type: 'create_calendar_event',
      },
    }, 201)

    await expect(
      planUpdate(),
    ).rejects.toThrow(
      'Unexpected source proposal response.',
    )
  })
})
