export interface IngestionResponse {
  document_id: string
  version_id: string
  version_number: number
  content_sha256: string
  status: 'created' | 'updated' | 'unchanged'
}

export interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
}

export interface ChatEvidence {
  quote: string
  start: number
  end: number
}

export interface URLSource {
  requested_url: string
  final_url: string
  media_type: string
  page_count: number | null
}

export interface ChatResponse {
  source: {
    document_id: string
    document_version_id: string
    version_number: number
    source_name: string
    source_sha256: string
    url_source: URLSource | null
  }

  provider: string
  model_name: string
  pipeline_version: string

  result: {
    state:
      | 'answered'
      | 'insufficient_information'
      | 'clarification_required'

    answer: string
    evidence: ChatEvidence[]
  }
}

export interface CalendarProposal {
  id: string
  extraction_id: string
  proposal_sha256: string

  status:
    | 'pending_approval'
    | 'approved'
    | 'rejected'
    | 'superseded'

  payload: {
    title: string
    local_start: string
    local_end: string
    utc_start: string
    utc_end: string
    timezone_name: string
    duration_minutes: number
    duration_source: string
    action_type: 'create_calendar_event'
    requires_approval: boolean
  }

  created_at: string
}

export interface InstructionResponse {
  source_type: 'user_instruction'
  document_id: string
  version_id: string
  extraction_id: string
  proposal: CalendarProposal
}

export class ApiError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function request<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  let response: Response

  try {
    response = await fetch(`/api${path}`, options)
  } catch {
    throw new ApiError(
      'Could not connect to NexusPilot. Check that the backend is running.',
      0,
    )
  }

  if (!response.ok) {
    let message = `Request failed (${response.status}).`

    try {
      const body = await response.json()

      if (typeof body.detail === 'string') {
        message = body.detail
      } else if (response.status === 422) {
        message = 'Please check the supplied information.'
      }
    } catch {
      // Retain the safe fallback message.
    }

    throw new ApiError(message, response.status)
  }

  try {
    return (await response.json()) as T
  } catch {
    throw new ApiError(
      'The server returned an invalid response.',
      response.status,
    )
  }
}

function postJSON<T>(
  path: string,
  body: unknown,
): Promise<T> {
  return request<T>(path, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(body),
  })
}

export async function uploadDocument(
  file: File,
): Promise<IngestionResponse> {
  if (file.size === 0) {
    throw new Error('The selected document is empty.')
  }

  if (file.size > 10 * 1024 * 1024) {
    throw new Error(
      'Documents must be smaller than or equal to 10 MB.',
    )
  }

  const name = file.name.toLowerCase()

  if (name.endsWith('.pdf')) {
    const body = new FormData()
    body.append('file', file)

    return request<IngestionResponse>(
      '/documents/pdf',
      {
        method: 'POST',
        body,
      },
    )
  }

  if (name.endsWith('.txt')) {
    const content = await file.text()

    if (!content.trim()) {
      throw new Error('The text document is empty.')
    }

    return postJSON<IngestionResponse>(
      '/documents',
      {
        source_name: file.name,
        content,
      },
    )
  }

  throw new Error(
    'Only PDF and TXT documents are supported.',
  )
}

export function submitURL(
  input: string,
): Promise<IngestionResponse> {
  let url: URL

  try {
    url = new URL(input.trim())
  } catch {
    throw new Error('Please enter a valid HTTPS URL.')
  }

  if (
    url.protocol !== 'https:' ||
    url.username ||
    url.password
  ) {
    throw new Error(
      'Only public HTTPS links are supported.',
    )
  }

  return postJSON<IngestionResponse>(
    '/documents/url',
    { url: url.href },
  )
}

export function buildHistory(
  messages: ChatMessage[],
): ChatMessage[] {
  return messages
    .slice(-12)
    .map((message) => ({
      role: message.role,
      content: Array.from(message.content)
        .slice(0, 2000)
        .join(''),
    }))
    .filter((message) => message.content.trim())
}

export function askSource(
  versionId: string,
  message: string,
  history: ChatMessage[],
): Promise<ChatResponse> {
  return postJSON<ChatResponse>(
    `/document-versions/${encodeURIComponent(versionId)}/chat`,
    {
      message,
      history: buildHistory(history),
    },
  )
}

export function createInstruction(
  instruction: string,
): Promise<InstructionResponse> {
  return postJSON<InstructionResponse>(
    '/instructions/proposals',
    { instruction },
  )
}


export interface RefinementResponse {
  superseded_proposal_id: string
  proposal: CalendarProposal
}

export interface AuthorizationResponse {
  id: string
  proposal_id: string
  proposal_sha256: string
  decision: 'approved' | 'rejected'
  created_at: string
}

export function refineProposal(
  proposal: CalendarProposal,
  message: string,
): Promise<RefinementResponse> {
  return postJSON<RefinementResponse>(
    `/proposals/${encodeURIComponent(proposal.id)}/refine`,
    {
      expected_sha256: proposal.proposal_sha256,
      message,
    },
  )
}

export function authorizeProposal(
  proposal: CalendarProposal,
  decision: 'approved' | 'rejected',
): Promise<AuthorizationResponse> {
  return postJSON<AuthorizationResponse>(
    `/proposals/${encodeURIComponent(proposal.id)}/authorization`,
    {
      expected_sha256: proposal.proposal_sha256,
      decision,
    },
  )
}

export function getProposal(
  proposalId: string,
): Promise<CalendarProposal> {
  return request<CalendarProposal>(
    `/proposals/${encodeURIComponent(proposalId)}`,
  )
}

export function listProposals(
  extractionId: string,
): Promise<CalendarProposal[]> {
  return request<CalendarProposal[]>(
    `/extractions/${encodeURIComponent(extractionId)}/proposals`,
  )
}


export type ExecutionStatus =
  | 'queued'
  | 'dispatching'
  | 'uncertain'
  | 'reconciling'
  | 'succeeded'
  | 'failed'
  | 'canceled'
  | 'needs_review'

export interface ExecutionRecord {
  id: string
  proposal_id: string
  authorization_id: string
  document_version_id: string
  proposal_sha256: string
  calendar_event_key: string
  action_type:
    | 'create_calendar_event'
    | 'update_calendar_event'
  status: ExecutionStatus
  attempt_count: number
  external_event_id: string | null
  last_error_code: string | null
  lease_expires_at: string | null
  created_at: string
  updated_at: string
}

export interface ExecutionOperation {
  execution_id: string
  status: ExecutionStatus
  lookup_attempted: boolean
  dispatch_attempted: boolean
  outcome_recorded: boolean
}

export function listExecutions(
  proposalId: string,
): Promise<ExecutionRecord[]> {
  return request<ExecutionRecord[]>(
    `/proposals/${encodeURIComponent(proposalId)}/executions`,
    { cache: 'no-store' },
  )
}

export function createExecution(
  proposalId: string,
): Promise<ExecutionRecord> {
  return request<ExecutionRecord>(
    `/proposals/${encodeURIComponent(proposalId)}/executions`,
    { method: 'POST' },
  )
}

export function getExecution(
  executionId: string,
): Promise<ExecutionRecord> {
  return request<ExecutionRecord>(
    `/executions/${encodeURIComponent(executionId)}`,
    { cache: 'no-store' },
  )
}

export function performExecutionOperation(
  executionId: string,
  operation: 'dispatch' | 'reconcile' | 'retry',
): Promise<ExecutionOperation> {
  return request<ExecutionOperation>(
    `/executions/${encodeURIComponent(executionId)}/${operation}`,
    { method: 'POST' },
  )
}

export function verifyExecutionBinding(
  record: ExecutionRecord,
  proposal: CalendarProposal,
  expectedId?: string,
): ExecutionRecord {
  const statuses: ExecutionStatus[] = [
    'queued',
    'dispatching',
    'uncertain',
    'reconciling',
    'succeeded',
    'failed',
    'canceled',
    'needs_review',
  ]

  if (
    !record ||
    !record.id ||
    record.proposal_id !== proposal.id ||
    record.proposal_sha256 !== proposal.proposal_sha256 ||
    record.action_type !== proposal.payload.action_type ||
    !statuses.includes(record.status) ||
    !Number.isInteger(record.attempt_count) ||
    record.attempt_count < 0 ||
    (expectedId && record.id !== expectedId)
  ) {
    throw new Error('Unexpected execution record.')
  }

  if (
    record.status === 'succeeded' &&
    !record.external_event_id
  ) {
    throw new Error(
      'Successful execution has no calendar event identifier.',
    )
  }

  return record
}
