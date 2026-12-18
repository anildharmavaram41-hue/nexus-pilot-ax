import {
  describe,
  expect,
  it,
  vi,
} from 'vitest'

import {
  fireEvent,
  render,
  screen,
} from '@testing-library/react'

import userEvent from '@testing-library/user-event'

import App from './App'

import type {
  CalendarProposal,
  ExecutionRecord,
  SourceExtraction,
} from './api'

const HASH = 'a'.repeat(64)
const REVISED_HASH = 'b'.repeat(64)
const SOURCE_HASH = 'c'.repeat(64)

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
    duration_source: 'explicit_request',
    action_type: 'create_calendar_event',
    requires_approval: true,
  },

  created_at: '2026-12-16T12:00:00Z',
}

const revised: CalendarProposal = {
  ...proposal,
  id: 'proposal-2',
  proposal_sha256: REVISED_HASH,

  payload: {
    ...proposal.payload,
    local_end: '2027-01-08T15:30:00+05:30',
    utc_end: '2027-01-08T10:00:00+00:00',
    duration_minutes: 60,
  },
}

const queued: ExecutionRecord = {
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

const uncertain: ExecutionRecord = {
  ...queued,
  status: 'uncertain',
  attempt_count: 1,
  last_error_code: 'provider_timeout',
}

const succeeded: ExecutionRecord = {
  ...queued,
  status: 'succeeded',
  attempt_count: 1,
  external_event_id: 'calendar-event-1',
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

function mockInstruction() {
  mockResponse({
    source_type: 'user_instruction',
    document_id: 'document-1',
    version_id: 'version-1',
    extraction_id: 'extraction-1',
    proposal,
  }, 201)
}

function mockAuthorization(
  target: CalendarProposal,
  decision: 'approved' | 'rejected',
) {
  mockResponse({
    id: 'authorization-1',
    proposal_id: target.id,
    proposal_sha256: target.proposal_sha256,
    decision,
    created_at: '2026-12-16T12:00:00Z',
  }, 201)
}

function mockOperation(
  status: ExecutionRecord['status'],
  dispatchAttempted: boolean,
) {
  mockResponse({
    execution_id: queued.id,
    status,
    lookup_attempted: !dispatchAttempted,
    dispatch_attempted: dispatchAttempted,
    outcome_recorded: true,
  })
}

function requestCount(
  path: string,
  method?: string,
) {
  return vi.mocked(fetch).mock.calls.filter(
    ([url, options]) =>
      String(url) === path &&
      (
        !method ||
        (options?.method ?? 'GET') === method
      ),
  ).length
}

async function sendMessage(
  user: ReturnType<typeof userEvent.setup>,
  content: string,
) {
  fireEvent.change(
    screen.getByRole('textbox', {
      name: 'Your message',
    }),
    {
      target: { value: content },
    },
  )

  await user.click(
    screen.getByRole('button', {
      name: 'Send message',
    }),
  )
}

async function prepareProposal(
  user: ReturnType<typeof userEvent.setup>,
) {
  mockInstruction()

  await sendMessage(
    user,
    'Schedule a technical interview on January 8, 2027 at 2:30 PM Asia/Kolkata for 30 minutes.',
  )

  await screen.findByRole('button', {
    name: 'Approve proposal',
  })
}

async function approveProposal(
  user: ReturnType<typeof userEvent.setup>,
) {
  mockAuthorization(proposal, 'approved')

  await user.click(
    screen.getByRole('button', {
      name: 'Approve proposal',
    }),
  )

  await screen.findByRole('button', {
    name: 'Execute calendar action',
  })
}

describe('NexusPilot agentic workflows', () => {
  it('supersedes the original proposal and approves only the revised fingerprint', async () => {
    const user = userEvent.setup()

    render(<App />)

    await prepareProposal(user)

    mockResponse({
      superseded_proposal_id: proposal.id,
      proposal: revised,
    }, 201)

    await sendMessage(
      user,
      'Actually, make it 60 minutes.',
    )

    expect(
      await screen.findByText(
        'Superseded — no longer actionable',
      ),
    ).toBeInTheDocument()

    expect(
      screen.getByText('60 minutes'),
    ).toBeInTheDocument()

    expect(
      screen.getAllByRole('button', {
        name: 'Approve proposal',
      }),
    ).toHaveLength(1)

    mockAuthorization(revised, 'approved')

    await user.click(
      screen.getByRole('button', {
        name: 'Approve proposal',
      }),
    )

    expect(
      await screen.findByText(
        'Approved — authorization recorded',
      ),
    ).toBeInTheDocument()

    expect(fetch).toHaveBeenCalledWith(
      '/api/proposals/proposal-2/authorization',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          expected_sha256: REVISED_HASH,
          decision: 'approved',
        }),
      }),
    )

    expect(
      requestCount(
        '/api/proposals/proposal-1/authorization',
        'POST',
      ),
    ).toBe(0)

    expect(
      requestCount(
        '/api/proposals/proposal-2/executions',
        'POST',
      ),
    ).toBe(0)
  })

  it('records rejection without creating an execution', async () => {
    const user = userEvent.setup()

    render(<App />)

    await prepareProposal(user)

    mockAuthorization(proposal, 'rejected')

    await user.click(
      screen.getByRole('button', {
        name: 'Reject',
      }),
    )

    expect(
      await screen.findByText('Rejected'),
    ).toBeInTheDocument()

    expect(
      screen.queryByRole('button', {
        name: 'Approve proposal',
      }),
    ).not.toBeInTheDocument()

    expect(
      screen.queryByRole('button', {
        name: 'Execute calendar action',
      }),
    ).not.toBeInTheDocument()

    expect(
      requestCount(
        '/api/proposals/proposal-1/executions',
        'POST',
      ),
    ).toBe(0)

    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it('executes an approved action and reads the persisted outcome', async () => {
    const user = userEvent.setup()

    render(<App />)

    await prepareProposal(user)
    await approveProposal(user)

    mockResponse([])
    mockResponse(queued, 201)
    mockOperation('succeeded', true)
    mockResponse(succeeded)

    await user.click(
      screen.getByRole('button', {
        name: 'Execute calendar action',
      }),
    )

    expect(
      await screen.findByText(
        'Execution succeeded — recorded outcome verified',
      ),
    ).toBeInTheDocument()

    expect(
      screen.getByText('calendar-event-1'),
    ).not.toBeVisible()

    await user.click(
      screen.getByText('Technical execution details'),
    )

    expect(
      screen.getByText('calendar-event-1'),
    ).toBeVisible()

    expect(
      screen.getByText('Attempts: 1'),
    ).toBeInTheDocument()

    expect(
      screen.queryByRole('button', {
        name: 'Execute calendar action',
      }),
    ).not.toBeInTheDocument()

    expect(
      requestCount(
        '/api/executions/execution-1/dispatch',
        'POST',
      ),
    ).toBe(1)

    expect(fetch).toHaveBeenLastCalledWith(
      '/api/executions/execution-1',
      { cache: 'no-store' },
    )
  })

  it('reconciles an uncertain outcome without another dispatch', async () => {
    const user = userEvent.setup()

    render(<App />)

    await prepareProposal(user)
    await approveProposal(user)

    mockResponse([])
    mockResponse(queued, 201)
    mockOperation('uncertain', true)
    mockResponse(uncertain)

    await user.click(
      screen.getByRole('button', {
        name: 'Execute calendar action',
      }),
    )

    expect(
      await screen.findByText(
        'Outcome uncertain — verification required',
      ),
    ).toBeInTheDocument()

    expect(
      screen.queryByText(
        'Execution succeeded — recorded outcome verified',
      ),
    ).not.toBeInTheDocument()

    mockResponse([uncertain])
    mockOperation('succeeded', false)
    mockResponse(succeeded)

    await user.click(
      screen.getByRole('button', {
        name: 'Reconcile outcome',
      }),
    )

    expect(
      await screen.findByText(
        'Execution succeeded — recorded outcome verified',
      ),
    ).toBeInTheDocument()

    expect(
      screen.getByText('Attempts: 1'),
    ).toBeInTheDocument()

    expect(
      screen.getByText('calendar-event-1'),
    ).not.toBeVisible()

    await user.click(
      screen.getByText('Technical execution details'),
    )

    expect(
      screen.getByText('calendar-event-1'),
    ).toBeVisible()

    expect(
      requestCount(
        '/api/executions/execution-1/dispatch',
        'POST',
      ),
    ).toBe(1)

    expect(
      requestCount(
        '/api/executions/execution-1/reconcile',
        'POST',
      ),
    ).toBe(1)

    expect(
      requestCount(
        '/api/executions/execution-1/retry',
        'POST',
      ),
    ).toBe(0)

    expect(
      screen.queryByRole('button', {
        name: 'Reconcile outcome',
      }),
    ).not.toBeInTheDocument()
  })

  it('requires a status check after losing the execution response', async () => {
    const user = userEvent.setup()

    render(<App />)

    await prepareProposal(user)
    await approveProposal(user)

    mockResponse([])

    vi.mocked(fetch).mockRejectedValueOnce(
      new Error('Response lost'),
    )

    await user.click(
      screen.getByRole('button', {
        name: 'Execute calendar action',
      }),
    )

    expect(
      await screen.findByRole('alert'),
    ).toHaveTextContent(
      'Execution status could not be confirmed.',
    )

    expect(
      screen.queryByRole('button', {
        name: 'Execute calendar action',
      }),
    ).not.toBeInTheDocument()

    mockResponse([queued])

    await user.click(
      screen.getByRole('button', {
        name: 'Check execution status',
      }),
    )

    expect(
      await screen.findByText(
        'Queued — awaiting dispatch',
      ),
    ).toBeInTheDocument()

    expect(
      screen.getByRole('button', {
        name: 'Execute calendar action',
      }),
    ).toBeEnabled()

    expect(
      requestCount(
        '/api/proposals/proposal-1/executions',
        'POST',
      ),
    ).toBe(1)

    expect(
      requestCount(
        '/api/executions/execution-1/dispatch',
        'POST',
      ),
    ).toBe(0)
  })

  it('turns a conversational source into an evidence-bound proposal', async () => {
    const user = userEvent.setup()

    render(<App />)

    await user.click(
      screen.getByRole('button', {
        name: 'Add a source link',
      }),
    )

    fireEvent.change(
      screen.getByRole('textbox', {
        name: 'Source URL',
      }),
      {
        target: {
          value: 'https://example.com/notice',
        },
      },
    )

    mockResponse({
      document_id: 'document-1',
      version_id: 'version-1',
      version_number: 1,
      content_sha256: SOURCE_HASH,
      status: 'created',
    }, 201)

    mockResponse({
      source: {
        document_id: 'document-1',
        document_version_id: 'version-1',
        version_number: 1,
        source_name: 'example.com',
        source_sha256: SOURCE_HASH,
        url_source: {
          requested_url: 'https://example.com/notice',
          final_url: 'https://example.com/notice',
          media_type: 'text/html',
          page_count: null,
        },
      },

      provider: 'test-provider',
      model_name: 'test-model',
      pipeline_version: '1.0.0',

      result: {
        state: 'answered',
        answer: 'Your interview is on January 8.',
        evidence: [
          { quote, start: 0, end: quote.length },
        ],
      },
    })

    await sendMessage(
      user,
      'When is my interview?',
    )

    expect(
      await screen.findByText(
        'Your interview is on January 8.',
      ),
    ).toBeInTheDocument()

    mockResponse([])
    mockResponse(extraction, 201)

    mockResponse({
      ...proposal,
      payload: {
        ...proposal.payload,
        duration_source: 'policy_default',
      },
    }, 201)

    await sendMessage(
      user,
      'Schedule this interview on my calendar.',
    )

    expect(
      await screen.findByRole('button', {
        name: 'Approve proposal',
      }),
    ).toBeInTheDocument()

    expect(
      screen.getByText(
        'Default duration — adjustable before approval',
      ),
    ).toBeInTheDocument()

    expect(
      screen.getAllByText(quote),
    ).toHaveLength(2)

    expect(
      requestCount(
        '/api/document-versions/version-1/extractions',
        'POST',
      ),
    ).toBe(1)

    expect(
      requestCount(
        '/api/extractions/extraction-1/proposals',
        'POST',
      ),
    ).toBe(1)

    expect(
      requestCount(
        '/api/instructions/proposals',
        'POST',
      ),
    ).toBe(0)

    expect(
      requestCount(
        '/api/proposals/proposal-1/authorization',
        'POST',
      ),
    ).toBe(0)
  })
})


describe('Change-aware rescheduling workflows', () => {
  const updatedHash = 'd'.repeat(64)

  const updatedQuote =
    'Technical interview on January 11, 2027 at 4:00 PM Asia/Kolkata.'

  const latestV1 = {
    id: 'version-1',
    document_id: 'document-1',
    version_number: 1,
    content_sha256: SOURCE_HASH,
    content: quote,
    created_at: '2026-12-16T12:00:00Z',
  }

  const latestV2 = {
    ...latestV1,
    id: 'version-2',
    version_number: 2,
    content_sha256: updatedHash,
    content: updatedQuote,
  }

  const updatedIngestion = {
    document_id: 'document-1',
    version_id: 'version-2',
    version_number: 2,
    content_sha256: updatedHash,
    status: 'updated',
  }

  const updatedExtraction: SourceExtraction = {
    ...extraction,
    id: 'extraction-2',
    document_version_id: 'version-2',
    source_sha256: updatedHash,

    result: {
      ...extraction.result,

      candidate: {
        ...extraction.result.candidate,
        date_text: 'January 11, 2027',
        time_text: '4:00 PM',
        evidence: updatedQuote,
      },

      evidence_start: 0,
      evidence_end: updatedQuote.length,
    },
  }

  const updateProposal: CalendarProposal = {
    ...proposal,
    id: 'update-proposal-1',
    extraction_id: updatedExtraction.id,
    proposal_sha256: REVISED_HASH,

    payload: {
      ...proposal.payload,
      action_type: 'update_calendar_event',
      local_start: '2027-01-11T16:00:00+05:30',
      local_end: '2027-01-11T16:30:00+05:30',
      utc_start: '2027-01-11T10:30:00+00:00',
      utc_end: '2027-01-11T11:00:00+00:00',

      update_target: {
        policy_version: '1.0.0',
        previous_execution_id: succeeded.id,
        previous_document_version_id: 'version-1',
        calendar_event_key: 'document-1',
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

  const updateQueued: ExecutionRecord = {
    ...queued,
    id: 'update-execution-1',
    proposal_id: updateProposal.id,
    authorization_id: 'update-authorization-1',
    document_version_id: 'version-2',
    proposal_sha256: REVISED_HASH,
    action_type: 'update_calendar_event',
  }

  const updateSucceeded: ExecutionRecord = {
    ...updateQueued,
    status: 'succeeded',
    attempt_count: 1,
    external_event_id: 'calendar-event-1',
  }

  type User = ReturnType<typeof userEvent.setup>

  async function prepareOriginalEvent(
    user: User,
    sourceType: 'file' | 'url',
    container: HTMLElement,
  ) {
    if (sourceType === 'url') {
      await user.click(
        screen.getByRole('button', {
          name: 'Add a source link',
        }),
      )

      fireEvent.change(
        screen.getByRole('textbox', {
          name: 'Source URL',
        }),
        {
          target: {
            value: 'https://example.com/notice',
          },
        },
      )
    } else {
      const input =
        container.querySelector<HTMLInputElement>(
          'input[type="file"]',
        )

      if (!input) {
        throw new Error('Original file input missing.')
      }

      fireEvent.change(input, {
        target: {
          files: [
            new File([quote], 'interview.txt', {
              type: 'text/plain',
            }),
          ],
        },
      })
    }

    mockResponse({
      document_id: 'document-1',
      version_id: 'version-1',
      version_number: 1,
      content_sha256: SOURCE_HASH,
      status: 'created',
    }, 201)

    mockResponse([])
    mockResponse(extraction, 201)
    mockResponse(proposal, 201)

    await sendMessage(
      user,
      'Schedule this interview on my calendar.',
    )

    await screen.findByRole('button', {
      name: 'Approve proposal',
    })

    expect(
      screen.queryByRole('button', {
        name: /refresh source|upload revised document/i,
      }),
    ).not.toBeInTheDocument()

    await approveProposal(user)

    mockResponse([])
    mockResponse(queued, 201)
    mockOperation('succeeded', true)
    mockResponse(succeeded)

    await user.click(
      screen.getByRole('button', {
        name: 'Execute calendar action',
      }),
    )

    await screen.findByText(
      'Execution succeeded — recorded outcome verified',
    )

    await screen.findByRole('button', {
      name: sourceType === 'url'
        ? 'Refresh source'
        : 'Upload revised document',
    })
  }

  async function refreshToVersionTwo(user: User) {
    mockResponse(latestV1)
    mockResponse(updatedIngestion, 201)

    await user.click(
      screen.getByRole('button', {
        name: 'Refresh source',
      }),
    )

    await screen.findByRole('button', {
      name: 'Prepare rescheduling proposal',
    })
  }

  async function prepareUpdate(user: User) {
    mockResponse([])
    mockResponse(updatedExtraction, 201)
    mockResponse(updateProposal, 201)

    await user.click(
      screen.getByRole('button', {
        name: 'Prepare rescheduling proposal',
      }),
    )

    await screen.findByText(
      'Calendar update proposal',
    )
  }

  async function approveUpdate(user: User) {
    mockAuthorization(updateProposal, 'approved')

    await user.click(
      screen.getByRole('button', {
        name: 'Approve proposal',
      }),
    )

    await screen.findByRole('button', {
      name: 'Execute calendar action',
    })
  }

  async function executeUpdate(
    user: User,
    result: ExecutionRecord,
  ) {
    mockResponse([])
    mockResponse(updateQueued, 201)

    mockResponse({
      execution_id: updateQueued.id,
      status: 'succeeded',
      lookup_attempted: false,
      dispatch_attempted: true,
      outcome_recorded: true,
    })

    mockResponse(result)

    await user.click(
      screen.getByRole('button', {
        name: 'Execute calendar action',
      }),
    )
  }

  it('uploads a revision and updates the same event after fresh approval', async () => {
    const user = userEvent.setup()
    const { container } = render(<App />)

    await prepareOriginalEvent(
      user,
      'file',
      container,
    )

    mockResponse(latestV1)
    mockResponse(updatedIngestion, 201)

    fireEvent.change(
      screen.getByLabelText('Revised document'),
      {
        target: {
          files: [
            new File(
              [updatedQuote],
              'revised-interview.txt',
              { type: 'text/plain' },
            ),
          ],
        },
      },
    )

    await screen.findByRole('button', {
      name: 'Prepare rescheduling proposal',
    })

    expect(
      screen.getByText(/Active source · Version 2/),
    ).toBeInTheDocument()

    expect(
      screen.getByText(
        'Superseded — no longer actionable',
      ),
    ).toBeInTheDocument()

    expect(
      requestCount(
        '/api/documents/document-1/versions',
        'POST',
      ),
    ).toBe(1)

    expect(
      requestCount('/api/documents', 'POST'),
    ).toBe(1)

    expect(
      screen.queryByRole('button', {
        name: 'Execute calendar action',
      }),
    ).not.toBeInTheDocument()

    await prepareUpdate(user)

    expect(
      screen.getByText('Previously scheduled'),
    ).toBeInTheDocument()

    expect(
      screen.getByText('Proposed revised schedule'),
    ).toBeInTheDocument()

    expect(
      screen.getByRole('textbox', {
        name: 'Your message',
      }),
    ).toBeDisabled()

    expect(
      requestCount(
        '/api/extractions/extraction-2/update-proposals',
        'POST',
      ),
    ).toBe(1)

    expect(
      requestCount(
        '/api/extractions/extraction-2/proposals',
        'POST',
      ),
    ).toBe(0)

    await approveUpdate(user)

    expect(fetch).toHaveBeenCalledWith(
      '/api/proposals/update-proposal-1/authorization',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          expected_sha256: REVISED_HASH,
          decision: 'approved',
        }),
      }),
    )

    await executeUpdate(user, updateSucceeded)

    expect(
      await screen.findByText(
        'Execution succeeded — recorded outcome verified',
      ),
    ).toBeInTheDocument()

    expect(
      screen.getByText('calendar-event-1'),
    ).not.toBeVisible()

    await user.click(
      screen.getByText('Technical execution details'),
    )

    expect(
      screen.getByText('calendar-event-1'),
    ).toBeVisible()

    expect(
      requestCount(
        '/api/executions/execution-1/dispatch',
        'POST',
      ),
    ).toBe(1)

    expect(
      requestCount(
        '/api/executions/update-execution-1/dispatch',
        'POST',
      ),
    ).toBe(1)

    expect(
      screen.queryByRole('button', {
        name: 'Upload revised document',
      }),
    ).not.toBeInTheDocument()
  })

  it('preserves the verified event when a URL source is unchanged', async () => {
    const user = userEvent.setup()
    const { container } = render(<App />)

    await prepareOriginalEvent(
      user,
      'url',
      container,
    )

    mockResponse(latestV1)

    mockResponse({
      document_id: 'document-1',
      version_id: 'version-1',
      version_number: 1,
      content_sha256: SOURCE_HASH,
      status: 'unchanged',
    })

    await user.click(
      screen.getByRole('button', {
        name: 'Refresh source',
      }),
    )

    expect(
      await screen.findByText(
        'The source is unchanged. Your existing calendar event remains unchanged.',
      ),
    ).toBeInTheDocument()

    expect(
      screen.getByText(/Active source · Version 1/),
    ).toBeInTheDocument()

    expect(
      screen.getByText(
        'Execution succeeded — recorded outcome verified',
      ),
    ).toBeInTheDocument()

    expect(
      screen.queryByRole('button', {
        name: 'Prepare rescheduling proposal',
      }),
    ).not.toBeInTheDocument()

    expect(
      requestCount(
        '/api/executions/execution-1/dispatch',
        'POST',
      ),
    ).toBe(1)
  })

  it('recovers a lost revision response through a read-only check and allows rejection', async () => {
    const user = userEvent.setup()
    const { container } = render(<App />)

    await prepareOriginalEvent(
      user,
      'url',
      container,
    )

    mockResponse(latestV1)

    vi.mocked(fetch).mockRejectedValueOnce(
      new Error('Revision response lost'),
    )

    await user.click(
      screen.getByRole('button', {
        name: 'Refresh source',
      }),
    )

    expect(
      await screen.findByRole('alert'),
    ).toHaveTextContent(
      'Source revision could not be confirmed.',
    )

    expect(
      screen.queryByRole('button', {
        name: 'Refresh source',
      }),
    ).not.toBeInTheDocument()

    mockResponse(latestV2)

    await user.click(
      screen.getByRole('button', {
        name: 'Check latest source',
      }),
    )

    await screen.findByRole('button', {
      name: 'Prepare rescheduling proposal',
    })

    expect(
      requestCount(
        '/api/documents/document-1/refresh',
        'POST',
      ),
    ).toBe(1)

    expect(
      requestCount(
        '/api/documents/document-1/versions/latest',
        'GET',
      ),
    ).toBe(2)

    await prepareUpdate(user)

    mockAuthorization(updateProposal, 'rejected')

    await user.click(
      screen.getByRole('button', {
        name: 'Reject',
      }),
    )

    expect(
      await screen.findByText('Rejected'),
    ).toBeInTheDocument()

    expect(
      requestCount(
        '/api/proposals/update-proposal-1/executions',
        'POST',
      ),
    ).toBe(0)
  })

  it('does not report update success for a different calendar event', async () => {
    const user = userEvent.setup()
    const { container } = render(<App />)

    await prepareOriginalEvent(
      user,
      'url',
      container,
    )

    await refreshToVersionTwo(user)
    await prepareUpdate(user)
    await approveUpdate(user)

    await executeUpdate(user, {
      ...updateSucceeded,
      external_event_id: 'unexpected-calendar-event',
    })

    expect(
      await screen.findByRole('alert'),
    ).toHaveTextContent(
      'Calendar update execution does not match the original event.',
    )

    expect(
      screen.queryByText(
        'Execution succeeded — recorded outcome verified',
      ),
    ).not.toBeInTheDocument()

    expect(
      screen.getByRole('button', {
        name: 'Check execution status',
      }),
    ).toBeEnabled()

    expect(
      screen.queryByRole('button', {
        name: 'Execute calendar action',
      }),
    ).not.toBeInTheDocument()
  })
})
