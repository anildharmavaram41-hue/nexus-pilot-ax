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

export interface CalendarUpdateTarget {
  policy_version: string
  previous_execution_id: string
  previous_document_version_id: string
  calendar_event_key: string
  external_event_id: string
  expected_revision: number

  previous_details: {
    title: string
    utc_start: string
    utc_end: string
    timezone_name: string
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
    action_type:
      | 'create_calendar_event'
      | 'update_calendar_event'
    requires_approval: boolean
    update_target?: CalendarUpdateTarget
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

async function uploadSource(
  file: File,
  documentId?: string,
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
      documentId
        ? `/documents/${encodeURIComponent(documentId)}/versions/pdf`
        : '/documents/pdf',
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
      documentId
        ? `/documents/${encodeURIComponent(documentId)}/versions`
        : '/documents',
      documentId
        ? { content }
        : { source_name: file.name, content },
    )
  }

  throw new Error(
    'Only PDF and TXT documents are supported.',
  )
}

export function uploadDocument(
  file: File,
): Promise<IngestionResponse> {
  return uploadSource(file)
}

export interface SourceVersionBinding {
  documentId: string
  versionId: string
  versionNumber: number
  contentSha256: string
}

export interface DocumentVersionDetail {
  id: string
  document_id: string
  version_number: number
  content_sha256: string
  content: string
  created_at: string
}

export function verifySourceRevision(
  result: IngestionResponse,
  current: SourceVersionBinding,
): IngestionResponse {
  if (
    !result ||
    result.document_id !== current.documentId ||
    !result.version_id ||
    !/^[a-f0-9]{64}$/.test(result.content_sha256)
  ) {
    throw new Error('Unexpected source revision binding.')
  }

  if (result.status === 'unchanged') {
    if (
      result.version_id !== current.versionId ||
      result.version_number !== current.versionNumber ||
      result.content_sha256 !== current.contentSha256
    ) {
      throw new Error('Inconsistent unchanged source response.')
    }

    return result
  }

  if (
    result.status !== 'updated' ||
    result.version_id === current.versionId ||
    result.version_number !== current.versionNumber + 1
  ) {
    throw new Error(
      'Unexpected source version. Check the latest source before proceeding.',
    )
  }

  return result
}

export async function uploadDocumentVersion(
  current: SourceVersionBinding,
  file: File,
): Promise<IngestionResponse> {
  const result = await uploadSource(
    file,
    current.documentId,
  )

  return verifySourceRevision(result, current)
}

export async function refreshDocumentSource(
  current: SourceVersionBinding,
): Promise<IngestionResponse> {
  const result = await request<IngestionResponse>(
    `/documents/${encodeURIComponent(current.documentId)}/refresh`,
    { method: 'POST' },
  )

  return verifySourceRevision(result, current)
}

export async function getLatestDocumentVersion(
  documentId: string,
): Promise<DocumentVersionDetail> {
  const result = await request<DocumentVersionDetail>(
    `/documents/${encodeURIComponent(documentId)}/versions/latest`,
    { cache: 'no-store' },
  )

  if (
    !result ||
    result.document_id !== documentId ||
    !result.id ||
    !Number.isInteger(result.version_number) ||
    result.version_number < 1 ||
    !/^[a-f0-9]{64}$/.test(result.content_sha256) ||
    typeof result.content !== 'string'
  ) {
    throw new Error('Unexpected latest source version.')
  }

  return result
}

export async function getDocumentVersion(
  source: SourceVersionBinding,
): Promise<DocumentVersionDetail> {
  const documentId =
    encodeURIComponent(source.documentId)

  const versionId =
    encodeURIComponent(source.versionId)

  const result = await request<DocumentVersionDetail>(
    `/documents/${documentId}/versions/${versionId}`,
    { cache: 'no-store' },
  )

  if (
    !result ||
    result.document_id !== source.documentId ||
    result.id !== source.versionId ||
    result.version_number !== source.versionNumber ||
    result.content_sha256 !== source.contentSha256 ||
    typeof result.content !== 'string'
  ) {
    throw new Error(
      'Retrieved content does not match the selected source version.',
    )
  }

  return result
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

  if (proposal.payload.action_type === 'update_calendar_event') {
    const target = proposal.payload.update_target

    if (
      !target ||
      record.calendar_event_key !== target.calendar_event_key ||
      record.document_version_id ===
        target.previous_document_version_id ||
      (
        record.status === 'succeeded' &&
        record.external_event_id !== target.external_event_id
      )
    ) {
      throw new Error(
        'Calendar update execution does not match the original event.',
      )
    }
  }

  return record
}


export interface SourceExtraction {
  id: string
  document_version_id: string
  source_sha256: string
  provider: string
  model_name: string
  pipeline_version: string

  result: {
    status:
      | 'evidence_matched'
      | 'needs_review'
      | 'no_event'
      | 'ambiguous'

    candidate: {
      state: 'candidate' | 'no_event' | 'ambiguous'
      title: string | null
      date_text: string | null
      time_text: string | null
      timezone_text: string | null
      evidence: string | null
    }

    evidence_start: number | null
    evidence_end: number | null
    missing_fields: string[]
  }

  created_at: string
}

export interface SourcePlanResult {
  proposal: CalendarProposal
  evidence: ChatEvidence[]
  reused: boolean
}

export function isSourceScheduleRequest(
  message: string,
): boolean {
  const normalized = message
    .trim()
    .toLowerCase()
    .replace(/[.!?]+$/, '')
    .replace(/\s+/g, ' ')

  return /^(please )?(schedule|add) (this|the) (interview|meeting|appointment|event)( (on|to) (my|the) calendar)?$/.test(
    normalized,
  )
}

function verifySourceExtraction(
  extraction: SourceExtraction,
  versionId: string,
  sourceHash: string,
): ChatEvidence {
  if (
    extraction.document_version_id !== versionId ||
    extraction.source_sha256 !== sourceHash
  ) {
    throw new Error(
      'Extraction does not match the selected source.',
    )
  }

  const result = extraction.result

  if (result.status === 'no_event') {
    throw new Error(
      'No schedulable event was found in this source.',
    )
  }

  if (result.status === 'ambiguous') {
    throw new Error(
      'The source contains ambiguous event information.',
    )
  }

  if (result.status === 'needs_review') {
    throw new Error(
      'The source is missing required event information: ' +
      result.missing_fields.join(', '),
    )
  }

  const quote = result.candidate.evidence
  const start = result.evidence_start
  const end = result.evidence_end

  if (
    result.status !== 'evidence_matched' ||
    result.candidate.state !== 'candidate' ||
    result.missing_fields.length !== 0 ||
    !quote ||
    typeof start !== 'number' ||
    typeof end !== 'number' ||
    !Number.isInteger(start) ||
    !Number.isInteger(end) ||
    start < 0 ||
    end - start !== Array.from(quote).length
  ) {
    throw new Error(
      'The event does not have valid source evidence.',
    )
  }

  return { quote, start, end }
}

interface PreviousCalendarAction {
  proposal: CalendarProposal
  execution: ExecutionRecord
}

function verifyUpdateTarget(
  proposal: CalendarProposal,
  previous: PreviousCalendarAction,
): void {
  const target = proposal.payload.update_target
  const oldEvent = previous.proposal.payload
  const execution = previous.execution

  if (
    proposal.payload.action_type !== 'update_calendar_event' ||
    proposal.payload.requires_approval !== true ||
    !target ||
    target.policy_version !== '1.0.0' ||
    target.previous_execution_id !== execution.id ||
    target.previous_document_version_id !==
      execution.document_version_id ||
    target.calendar_event_key !== execution.calendar_event_key ||
    target.external_event_id !== execution.external_event_id ||
    target.expected_revision !== 1 ||
    proposal.payload.duration_minutes !== oldEvent.duration_minutes ||
    target.previous_details?.title !== oldEvent.title ||
    target.previous_details?.utc_start !== oldEvent.utc_start ||
    target.previous_details?.utc_end !== oldEvent.utc_end ||
    target.previous_details?.timezone_name !== oldEvent.timezone_name
  ) {
    throw new Error(
      'Update proposal does not match the previously verified calendar event.',
    )
  }
}

export async function planSourceUpdate(
  current: SourceVersionBinding,
  previousProposal: CalendarProposal,
  previousExecution: ExecutionRecord,
  onActivity: (activity: string) => void,
): Promise<SourcePlanResult> {
  verifyExecutionBinding(
    previousExecution,
    previousProposal,
  )

  if (
    previousProposal.status !== 'approved' ||
    previousProposal.payload.action_type !== 'create_calendar_event' ||
    previousExecution.status !== 'succeeded' ||
    previousExecution.attempt_count < 1 ||
    previousExecution.calendar_event_key !== current.documentId ||
    previousExecution.document_version_id === current.versionId ||
    current.versionNumber < 2
  ) {
    throw new Error(
      'Rescheduling requires a revised source and a previously verified creation.',
    )
  }

  return planSourceEvent(
    current.versionId,
    current.contentSha256,
    onActivity,
    {
      proposal: previousProposal,
      execution: previousExecution,
    },
  )
}

export async function planSourceEvent(
  versionId: string,
  sourceHash: string,
  onActivity: (activity: string) => void,
  previous?: PreviousCalendarAction,
): Promise<SourcePlanResult> {
  const expectedAction = previous
    ? 'update_calendar_event'
    : 'create_calendar_event'

  const versionPath =
    `/document-versions/${encodeURIComponent(versionId)}`

  onActivity('Checking previous source extractions…')

  const extractions = await request<SourceExtraction[]>(
    `${versionPath}/extractions`,
    { cache: 'no-store' },
  )

  if (!Array.isArray(extractions)) {
    throw new Error('Invalid extraction history.')
  }

  const existing: {
    extraction: SourceExtraction
    proposal: CalendarProposal
  }[] = []

  for (const extraction of extractions) {
    if (
      extraction.document_version_id !== versionId ||
      extraction.source_sha256 !== sourceHash
    ) {
      throw new Error(
        'Unexpected extraction history.',
      )
    }

    const proposals = await request<CalendarProposal[]>(
      `/extractions/${encodeURIComponent(extraction.id)}/proposals`,
      { cache: 'no-store' },
    )

    if (!Array.isArray(proposals)) {
      throw new Error('Invalid proposal history.')
    }

    for (const proposal of proposals) {
      if (proposal.extraction_id !== extraction.id) {
        throw new Error('Unexpected proposal binding.')
      }

      existing.push({ extraction, proposal })
    }
  }

  // Do not create another proposal if this version
  // already has an unresolved or completed action.

  if (existing.length > 0) {
    const active = existing.filter(
      ({ proposal }) => proposal.status !== 'superseded',
    )

    if (
      active.length === 1 &&
      active[0].proposal.status === 'pending_approval' &&
      active[0].proposal.payload.action_type ===
        expectedAction
    ) {
      const { extraction, proposal } = active[0]

      if (previous) {
        verifyUpdateTarget(proposal, previous)
      }

      return {
        proposal,
        evidence: [
          verifySourceExtraction(
            extraction,
            versionId,
            sourceHash,
          ),
        ],
        reused: true,
      }
    }

    throw new Error(
      'This source version already has an action history. ' +
      'Review its existing proposal before creating another.',
    )
  }

  // Reuse a previously persisted, evidence-matched
  // extraction if one exists.

  let extraction = extractions.find(
    (record) =>
      record.result.status === 'evidence_matched',
  )

  if (!extraction) {
    onActivity('Extracting event details from the original source…')

    extraction = await request<SourceExtraction>(
      `${versionPath}/extractions`,
      { method: 'POST' },
    )
  }

  const evidence = verifySourceExtraction(
    extraction,
    versionId,
    sourceHash,
  )

  onActivity(
    previous
      ? 'Preparing a verified calendar update proposal…'
      : 'Preparing a source-bound calendar proposal…',
  )

  const endpoint = previous
    ? 'update-proposals'
    : 'proposals'

  const proposal = await postJSON<CalendarProposal>(
    `/extractions/${encodeURIComponent(extraction.id)}/${endpoint}`,
    previous
      ? {
          duration_minutes:
            previous.proposal.payload.duration_minutes,
        }
      : {},
  )

  if (
    proposal.extraction_id !== extraction.id ||
    proposal.status !== 'pending_approval' ||
    proposal.payload.action_type !== expectedAction
  ) {
    throw new Error(
      'Unexpected source proposal response.',
    )
  }

  if (previous) {
    verifyUpdateTarget(proposal, previous)
  }

  return {
    proposal,
    evidence: [evidence],
    reused: false,
  }
}
