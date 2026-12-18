import {
  useEffect,
  useRef,
  useState,
} from 'react'

import {
  ArrowUp,
  CalendarDays,
  FileText,
  Globe,
  Link2,
  LoaderCircle,
  Monitor,
  Moon,
  Paperclip,
  Plus,
  ShieldCheck,
  Sun,
  X,
} from 'lucide-react'

import {
  ApiError,
  askSource,
  createInstruction,
  refineProposal,
  authorizeProposal,
  getProposal,
  listProposals,
  listExecutions,
  createExecution,
  getExecution,
  performExecutionOperation,
  verifyExecutionBinding,
  planSourceEvent,
  planSourceUpdate,
  uploadDocumentVersion,
  refreshDocumentSource,
  getLatestDocumentVersion,
  verifySourceRevision,
  isSourceScheduleRequest,
  submitURL,
  uploadDocument,
} from './api'

import type {
  CalendarProposal,
  ChatEvidence,
  ChatMessage,
  ChatResponse,
  ExecutionRecord,
  IngestionResponse,
} from './api'

import { isDirectScheduleRequest } from './intent'

import SourceViewer from './SourceViewer'

import './App.css'
import './Conversation.css'

type Theme = 'light' | 'dark' | 'system'

interface ActiveSource {
  documentId: string
  versionId: string
  versionNumber: number
  contentSha256: string
  name: string
  url?: string
}

interface VerifiedCalendarCreation {
  proposal: CalendarProposal
  execution: ExecutionRecord
}

interface ConversationMessage extends ChatMessage {
  id: number
  evidence?: ChatEvidence[]
  evidenceLabel?: string
  source?: ChatResponse['source']
  proposal?: CalendarProposal
}

const THEME_STORAGE_KEY = 'nexuspilot-theme'

function getInitialTheme(): Theme {
  try {
    const saved = localStorage.getItem(
      THEME_STORAGE_KEY,
    )

    if (
      saved === 'light' ||
      saved === 'dark' ||
      saved === 'system'
    ) {
      return saved
    }
  } catch {
    // Storage may be unavailable.
  }

  return 'light'
}

function NexusLogo({
  size = 32,
}: {
  size?: number
}) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 40 40"
      fill="none"
      aria-hidden="true"
    >
      <path
        d="M6 32 V8 L34 32 V8"
        stroke="currentColor"
        strokeWidth="4.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />

      <circle
        cx="34"
        cy="8"
        r="3.8"
        fill="#2459df"
      />
    </svg>
  )
}

const themeOptions = [
  {
    value: 'light' as const,
    label: 'Light theme',
    icon: Sun,
  },
  {
    value: 'dark' as const,
    label: 'Dark theme',
    icon: Moon,
  },
  {
    value: 'system' as const,
    label: 'System theme',
    icon: Monitor,
  },
]

function formatDateTime(
  value: string,
  timezone: string,
) {
  return new Intl.DateTimeFormat('en-US', {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone: timezone,
  }).format(new Date(value))
}

function ProposalPreview({
  proposal,
  isCurrent,
  disabled,
  uncertain,
  onDecision,
}: {
  proposal: CalendarProposal
  isCurrent: boolean
  disabled: boolean
  uncertain: boolean
  onDecision: (
    decision: 'approved' | 'rejected'
  ) => void
}) {
  const event = proposal.payload

  return (
    <article className="proposal-card">
      <div className="proposal-heading">
        <div className="proposal-icon">
          <CalendarDays size={23} />
        </div>

        <div>
          <span className="eyebrow">
            {event.action_type === 'update_calendar_event'
              ? 'Calendar update proposal'
              : 'Calendar proposal'}
          </span>
          <h3>{event.title}</h3>
        </div>
      </div>

      {event.update_target && (
        <div className="previous-event">
          <span className="eyebrow">
            Previously scheduled
          </span>

          <strong>
            {event.update_target.previous_details.title}
          </strong>

          <p>
            {formatDateTime(
              event.update_target.previous_details.utc_start,
              event.update_target.previous_details.timezone_name,
            )}
            {' — '}
            {formatDateTime(
              event.update_target.previous_details.utc_end,
              event.update_target.previous_details.timezone_name,
            )}
          </p>

          <p>
            {event.update_target.previous_details.timezone_name}
          </p>

        </div>
      )}

      {event.update_target && (
        <div className="revised-event-heading">
          <CalendarDays size={16} />
          <strong>Proposed revised schedule</strong>
        </div>
      )}

      <dl className="proposal-details">
        <div>
          <dt>Starts</dt>
          <dd>
            {formatDateTime(
              event.utc_start,
              event.timezone_name,
            )}
          </dd>
        </div>

        <div>
          <dt>Ends</dt>
          <dd>
            {formatDateTime(
              event.utc_end,
              event.timezone_name,
            )}
          </dd>
        </div>

        <div>
          <dt>Timezone</dt>
          <dd>{event.timezone_name}</dd>
        </div>

        <div>
          <dt>Duration</dt>
          <dd>
            {event.duration_minutes} minutes
            {event.duration_source === 'policy_default' && (
              <small className="duration-default">
                Default duration — adjustable before approval
              </small>
            )}
          </dd>
        </div>
      </dl>

      <div className="proposal-status">
        <ShieldCheck size={18} />
        <span>
          {uncertain && isCurrent
            ? 'Last confirmed: '
            : ''}
          {{
            pending_approval:
              'Pending approval — not executed',
            approved:
              'Approved — authorization recorded',
            rejected:
              'Rejected',
            superseded:
              'Superseded — no longer actionable',
          }[proposal.status]}
        </span>
      </div>

      {isCurrent &&
        proposal.status === 'pending_approval' && (
          <>
            <p className="proposal-note">
              {event.action_type === 'update_calendar_event'
                ? 'This updates the existing event and preserves its duration. Review and approve the revised details.'
                : 'Adjust the duration in the conversation or approve these exact details.'}
            </p>

            <div className="proposal-actions">
              <button
                type="button"
                className="reject-button"
                disabled={disabled}
                onClick={() => onDecision('rejected')}
              >
                Reject
              </button>

              <button
                type="button"
                className="approve-button"
                disabled={disabled}
                onClick={() => onDecision('approved')}
              >
                Approve proposal
              </button>
            </div>
          </>
        )}
    </article>
  )
}

function App() {
  const [theme, setTheme] =
    useState<Theme>(getInitialTheme)

  const [message, setMessage] = useState('')
  const [attachment, setAttachment] =
    useState<File | null>(null)

  const [showLink, setShowLink] = useState(false)
  const [sourceUrl, setSourceUrl] = useState('')

  const [source, setSource] =
    useState<ActiveSource | null>(null)

  const [messages, setMessages] =
    useState<ConversationMessage[]>([])

  const [proposal, setProposal] =
    useState<CalendarProposal | null>(null)

  const [proposalUncertain, setProposalUncertain] =
    useState(false)

  const [execution, setExecution] =
    useState<ExecutionRecord | null>(null)

  const [executionNeedsCheck, setExecutionNeedsCheck] =
    useState(false)

  const [previousAction, setPreviousAction] =
    useState<VerifiedCalendarCreation | null>(null)

  const [revisionNeedsCheck, setRevisionNeedsCheck] =
    useState(false)

  const [historyStart, setHistoryStart] = useState(0)

  const revisionInput = useRef<HTMLInputElement>(null)

  const [busy, setBusy] = useState(false)
  const [activity, setActivity] = useState('')
  const [error, setError] = useState('')

  const [instructionUncertain, setInstructionUncertain] =
    useState(false)

  const fileInput = useRef<HTMLInputElement>(null)
  const composer = useRef<HTMLTextAreaElement>(null)
  const linkInput = useRef<HTMLInputElement>(null)
  const conversationEnd = useRef<HTMLDivElement>(null)

  const sending = useRef(false)
  const nextMessageId = useRef(0)

  const inConversation =
    messages.length > 0 || source !== null || busy

  const canChooseSource =
    !busy && !source && !proposal && !instructionUncertain

  const revisionEligible = Boolean(
    source &&
    proposal?.status === 'approved' &&
    proposal.payload.action_type === 'create_calendar_event' &&
    execution?.status === 'succeeded' &&
    execution.document_version_id === source.versionId &&
    execution.calendar_event_key === source.documentId &&
    execution.external_event_id &&
    !executionNeedsCheck &&
    !proposalUncertain &&
    !previousAction
  )

  const canSend =
    !busy &&
    !revisionNeedsCheck &&
    (
      !proposal ||
      (
        proposal.status === 'pending_approval' &&
        proposal.payload.action_type === 'create_calendar_event'
      )
    ) &&
    !proposalUncertain &&
    !instructionUncertain &&
    Boolean(
      message.trim() ||
      attachment ||
      (showLink && sourceUrl.trim()),
    )

  useEffect(() => {
    const media = window.matchMedia(
      '(prefers-color-scheme: dark)',
    )

    function applyTheme() {
      const resolved =
        theme === 'system'
          ? media.matches
            ? 'dark'
            : 'light'
          : theme

      document.documentElement.dataset.theme =
        resolved
    }

    applyTheme()

    try {
      localStorage.setItem(
        THEME_STORAGE_KEY,
        theme,
      )
    } catch {
      // Theme still works without persistence.
    }

    media.addEventListener('change', applyTheme)

    return () => {
      media.removeEventListener(
        'change',
        applyTheme,
      )
    }
  }, [theme])

  useEffect(() => {
    if (showLink) {
      linkInput.current?.focus()
    }
  }, [showLink])

  useEffect(() => {
    const textarea = composer.current

    if (textarea) {
      textarea.style.height = 'auto'
      textarea.style.height =
        `${Math.min(textarea.scrollHeight, 240)}px`
    }
  }, [message, inConversation])

  useEffect(() => {
    conversationEnd.current?.scrollIntoView({
      block: 'nearest',
    })
  }, [messages, busy, activity])

  function selectDocument() {
    if (canChooseSource) {
      fileInput.current?.click()
    }
  }

  function openLinkInput() {
    if (!canChooseSource) return

    setAttachment(null)
    setShowLink(true)
  }

  function planEvent() {
    setMessage('Schedule a meeting on ')
    composer.current?.focus()
  }

  function resetConversation() {
    if (sending.current) return

    setMessages([])
    setSource(null)
    setProposal(null)
    setMessage('')
    setAttachment(null)
    setSourceUrl('')
    setShowLink(false)
    setError('')
    setActivity('')
    setInstructionUncertain(false)
    setProposalUncertain(false)
    setExecution(null)
    setExecutionNeedsCheck(false)
    setPreviousAction(null)
    setRevisionNeedsCheck(false)
    setHistoryStart(0)
  }

  function updateProposal(updated: CalendarProposal) {
    setProposal(updated)

    setMessages((previous) =>
      previous.map((entry) =>
        entry.proposal?.id === updated.id
          ? { ...entry, proposal: updated }
          : entry,
      ),
    )
  }

  function handleProposalFailure(failure: unknown) {
    const confirmedValidationFailure =
      failure instanceof ApiError &&
      failure.status === 422

    if (!confirmedValidationFailure) {
      setProposalUncertain(true)
    }

    setError(
      failure instanceof Error
        ? failure.message
        : 'Could not confirm the proposal outcome.',
    )
  }

  async function decideProposal(
    decision: 'approved' | 'rejected',
  ) {
    if (
      !proposal ||
      proposal.status !== 'pending_approval' ||
      sending.current ||
      proposalUncertain
    ) return

    const current = proposal

    sending.current = true
    setBusy(true)
    setError('')
    setActivity('Recording your decision…')

    try {
      const result = await authorizeProposal(
        current,
        decision,
      )

      if (
        result.proposal_id !== current.id ||
        result.proposal_sha256 !==
          current.proposal_sha256 ||
        result.decision !== decision
      ) {
        throw new Error(
          'Unexpected authorization response.',
        )
      }

      updateProposal({
        ...current,
        status: result.decision,
      })
    } catch (failure) {
      handleProposalFailure(failure)
    } finally {
      sending.current = false
      setBusy(false)
      setActivity('')
    }
  }

  async function checkProposalStatus() {
    if (!proposal || sending.current) return

    const current = proposal

    sending.current = true
    setBusy(true)
    setError('')
    setActivity('Checking stored proposal status…')

    try {
      const stored = await getProposal(current.id)

      if (
        stored.id !== current.id ||
        stored.proposal_sha256 !==
          current.proposal_sha256 ||
        stored.extraction_id !== current.extraction_id
      ) {
        throw new Error(
          'Unexpected stored proposal identity.',
        )
      }

      if (stored.status === 'superseded') {
        const records = await listProposals(
          stored.extraction_id,
        )

        const active = records.filter((record) =>
          record.id !== stored.id &&
          record.extraction_id === stored.extraction_id &&
          (
            record.status === 'pending_approval' ||
            record.status === 'approved'
          ),
        )

        if (active.length > 1) {
          throw new Error(
            'Multiple active proposals require manual review.',
          )
        }

        updateProposal(stored)

        if (active.length === 1) {
          const replacement = active[0]

          setProposal(replacement)

          setMessages((previous) => [
            ...previous,
            {
              id: ++nextMessageId.current,
              role: 'assistant',
              content:
                'Recovered the active replacement proposal.',
              proposal: replacement,
            },
          ])
        }
      } else {
        updateProposal(stored)
      }

      setProposalUncertain(false)
    } catch (failure) {
      handleProposalFailure(failure)
    } finally {
      sending.current = false
      setBusy(false)
      setActivity('')
    }
  }

  async function runExecution(
    operation: 'execute' | 'check' | 'reconcile' | 'retry',
  ) {
    if (
      !proposal ||
      proposal.status !== 'approved' ||
      proposalUncertain ||
      revisionNeedsCheck ||
      sending.current
    ) return

    if (executionNeedsCheck && operation !== 'check') {
      return
    }

    const currentProposal = proposal

    sending.current = true
    setBusy(true)
    setError('')
    setActivity('Checking stored execution…')

    try {
      const records = await listExecutions(
        currentProposal.id,
      )

      if (!Array.isArray(records) || records.length > 1) {
        throw new Error(
          'Unexpected execution history. Manual review required.',
        )
      }

      let currentExecution: ExecutionRecord | null =
        records.length === 1
          ? verifyExecutionBinding(
              records[0],
              currentProposal,
              execution?.id,
            )
          : null

      if (execution && !currentExecution) {
        throw new Error(
          'Previously recorded execution could not be located.',
        )
      }

      setExecution(currentExecution)

      if (operation === 'check') {
        setExecutionNeedsCheck(false)
        return
      }

      if (operation === 'execute') {
        if (!currentExecution) {
          setActivity('Creating durable execution record…')

          currentExecution = verifyExecutionBinding(
            await createExecution(currentProposal.id),
            currentProposal,
          )

          setExecution(currentExecution)
        }

        if (currentExecution.status !== 'queued') {
          setExecutionNeedsCheck(false)
          return
        }
      }

      if (!currentExecution) {
        throw new Error('No execution record exists.')
      }

      if (
        operation === 'retry' &&
        currentExecution.status !== 'uncertain'
      ) {
        setExecutionNeedsCheck(false)
        return
      }

      if (
        operation === 'reconcile' &&
        ![
          'uncertain',
          'dispatching',
          'reconciling',
        ].includes(currentExecution.status)
      ) {
        setExecutionNeedsCheck(false)
        return
      }

      const action =
        operation === 'execute'
          ? 'dispatch'
          : operation

      setActivity(
        action === 'dispatch'
          ? 'Executing calendar action…'
          : action === 'reconcile'
            ? 'Reconciling calendar outcome…'
            : 'Checking outcome before retry…',
      )

      const result = await performExecutionOperation(
        currentExecution.id,
        action,
      )

      if (
        result.execution_id !== currentExecution.id
      ) {
        throw new Error(
          'Unexpected execution operation response.',
        )
      }

      setActivity('Verifying recorded outcome…')

      const verified = verifyExecutionBinding(
        await getExecution(currentExecution.id),
        currentProposal,
        currentExecution.id,
      )

      setExecution(verified)
      setExecutionNeedsCheck(false)
    } catch (failure) {
      setExecutionNeedsCheck(true)

      setError(
        'Execution status could not be confirmed. ' +
        'Check the stored status before continuing. ' +
        (
          failure instanceof Error
            ? failure.message
            : ''
        ),
      )
    } finally {
      sending.current = false
      setBusy(false)
      setActivity('')
    }
  }

  function applySourceRevision(
    result: IngestionResponse,
  ) {
    if (!source || !proposal || !execution) {
      throw new Error('Previous calendar context is unavailable.')
    }

    verifySourceRevision(result, source)

    if (result.status === 'unchanged') {
      setMessages((previous) => [
        ...previous,
        {
          id: ++nextMessageId.current,
          role: 'assistant',
          content:
            'The source is unchanged. Your existing calendar event remains unchanged.',
        },
      ])

      return
    }

    setPreviousAction({ proposal, execution })

    setSource({
      ...source,
      versionId: result.version_id,
      versionNumber: result.version_number,
      contentSha256: result.content_sha256,
    })

    updateProposal({
      ...proposal,
      status: 'superseded',
    })

    setProposal(null)
    setExecution(null)
    setExecutionNeedsCheck(false)
    setProposalUncertain(false)
    setMessage('')

    // Preserve visible history, but do not send
    // outdated answers to the new source's chat.

    setHistoryStart(messages.length + 1)

    setMessages((previous) => [
      ...previous,
      {
        id: ++nextMessageId.current,
        role: 'assistant',
        content:
          'Source updated to version ' +
          result.version_number +
          '. Your original calendar event has not been changed. ' +
          'Review the revised source or prepare a rescheduling proposal.',
      },
    ])
  }

  async function reviseSource(file?: File) {
    if (
      !source ||
      !revisionEligible ||
      revisionNeedsCheck ||
      sending.current
    ) return

    sending.current = true
    setBusy(true)
    setError('')
    setActivity('Checking current source version…')

    try {
      const latest = await getLatestDocumentVersion(
        source.documentId,
      )

      if (
        latest.id !== source.versionId ||
        latest.version_number !== source.versionNumber ||
        latest.content_sha256 !== source.contentSha256
      ) {
        throw new Error(
          'The stored source has changed. Check its latest version.',
        )
      }

      setActivity('Checking revised source…')

      const result = file
        ? await uploadDocumentVersion(source, file)
        : await refreshDocumentSource(source)

      applySourceRevision(result)
      setRevisionNeedsCheck(false)
    } catch (failure) {
      setRevisionNeedsCheck(true)

      setError(
        'Source revision could not be confirmed. ' +
        'Check the latest stored source before continuing. ' +
        (
          failure instanceof Error
            ? failure.message
            : ''
        ),
      )
    } finally {
      sending.current = false
      setBusy(false)
      setActivity('')
    }
  }

  async function checkSourceRevision() {
    if (
      !source ||
      !revisionEligible ||
      sending.current
    ) return

    sending.current = true
    setBusy(true)
    setError('')
    setActivity('Checking stored source version…')

    try {
      const latest = await getLatestDocumentVersion(
        source.documentId,
      )

      applySourceRevision({
        document_id: latest.document_id,
        version_id: latest.id,
        version_number: latest.version_number,
        content_sha256: latest.content_sha256,
        status: latest.id === source.versionId
          ? 'unchanged'
          : 'updated',
      })

      setRevisionNeedsCheck(false)
    } catch (failure) {
      setRevisionNeedsCheck(true)

      setError(
        failure instanceof Error
          ? failure.message
          : 'Source version requires manual review.',
      )
    } finally {
      sending.current = false
      setBusy(false)
      setActivity('')
    }
  }

  async function sendMessage(
    override?: string,
  ) {
    if (
      sending.current ||
      busy ||
      revisionNeedsCheck
    ) return

    if (override) {
      if (
        !source ||
        proposal ||
        proposalUncertain ||
        instructionUncertain
      ) return
    } else if (!canSend) {
      return
    }

    const hasLink = showLink && sourceUrl.trim()

    if (showLink && !hasLink) {
      setError('Please enter a source URL.')
      return
    }

    const question =
      override ||
      message.trim() ||
      'What is this source about?'

    if (
      !proposal &&
      !source &&
      !attachment &&
      !hasLink &&
      isSourceScheduleRequest(question)
    ) {
      setError(
        'Attach a document or add a link before scheduling its event.',
      )
      return
    }

    sending.current = true
    setBusy(true)
    setError('')

    let currentSource = source
    let submittingInstruction = false
    let submittingRefinement = false

    try {
      if (attachment) {
        setActivity('Reading your document…')

        const result = await uploadDocument(
          attachment,
        )

        currentSource = {
          documentId: result.document_id,
          versionId: result.version_id,
          versionNumber: result.version_number,
          contentSha256: result.content_sha256,
          name: attachment.name,
        }

        setSource(currentSource)
        setAttachment(null)
      } else if (hasLink) {
        setActivity('Retrieving your source…')

        const result = await submitURL(sourceUrl)

        currentSource = {
          documentId: result.document_id,
          versionId: result.version_id,
          versionNumber: result.version_number,
          contentSha256: result.content_sha256,
          name: sourceUrl.trim(),
          url: sourceUrl.trim(),
        }

        setSource(currentSource)
        setShowLink(false)
        setSourceUrl('')
      }

      let reply: ConversationMessage

      if (proposal) {
        submittingRefinement = true
        setActivity('Refining your proposal…')

        const result = await refineProposal(
          proposal,
          question,
        )

        const replacement = result.proposal

        if (
          result.superseded_proposal_id !== proposal.id ||
          replacement.id === proposal.id ||
          replacement.extraction_id !== proposal.extraction_id ||
          replacement.proposal_sha256 === proposal.proposal_sha256 ||
          replacement.status !== 'pending_approval'
        ) {
          throw new Error(
            'Unexpected proposal refinement response.',
          )
        }

        updateProposal({
          ...proposal,
          status: 'superseded',
        })

        setProposal(replacement)

        reply = {
          id: ++nextMessageId.current,
          role: 'assistant',
          content:
            'I have updated the meeting duration. Please review the revised proposal.',
          proposal: replacement,
        }
      } else if (
        currentSource &&
        isSourceScheduleRequest(question)
      ) {
        const result = previousAction
          ? await planSourceUpdate(
              currentSource,
              previousAction.proposal,
              previousAction.execution,
              setActivity,
            )
          : await planSourceEvent(
              currentSource.versionId,
              currentSource.contentSha256,
              setActivity,
            )

        setProposal(result.proposal)

        const defaultDuration =
          result.proposal.payload.duration_source ===
          'policy_default'

        reply = {
          id: ++nextMessageId.current,
          role: 'assistant',
          content:
            (
              previousAction
                ? 'I prepared an update to your existing calendar event. Its duration is preserved. '
                : result.reused
                  ? 'I found an existing pending proposal for this source. '
                  : 'I prepared a calendar proposal from your original source. '
            ) +
            (
              defaultDuration
                ? 'The duration is a planning default. You can adjust it before approving. '
                : ''
            ) +
            'Review the details before approval.',
          evidence: result.evidence,
          evidenceLabel:
            currentSource.name +
            ' · Version ' +
            currentSource.versionNumber,
          proposal: result.proposal,
        }
      } else if (currentSource) {
        setActivity('Understanding your question…')

        const result = await askSource(
          currentSource.versionId,
          question,
          source ? messages.slice(historyStart) : [],
        )

        if (
          result.source.document_version_id !==
          currentSource.versionId ||
          result.source.source_sha256 !==
            currentSource.contentSha256
        ) {
          throw new Error(
            'The answer references an unexpected source version.',
          )
        }

        setSource({
          ...currentSource,
          name: result.source.source_name,
          url: result.source.url_source?.final_url,
        })

        reply = {
          id: ++nextMessageId.current,
          role: 'assistant',
          content: result.result.answer,
          evidence: result.result.evidence,
          source: result.source,
        }
      } else if (isDirectScheduleRequest(question)) {
        setActivity('Preparing your calendar proposal…')

        submittingInstruction = true

        const result = await createInstruction(
          question,
        )

        setProposal(result.proposal)

        reply = {
          id: ++nextMessageId.current,
          role: 'assistant',
          content:
            'Your calendar proposal is ready. Review the details below.',
          proposal: result.proposal,
        }
      } else {
        reply = {
          id: ++nextMessageId.current,
          role: 'assistant',
          content:
            'I can help you understand documents and public links, ' +
            'or prepare calendar proposals. ' +
            'Attach a source to ask questions about it, ' +
            'or describe an event you would like to schedule. ' +
            'General knowledge chat is not supported yet.',
        }
      }

      const userMessage: ConversationMessage = {
        id: ++nextMessageId.current,
        role: 'user',
        content: question,
      }

      setMessages((previous) => [
        ...previous,
        userMessage,
        reply,
      ])

      setMessage('')
    } catch (failure) {
      if (submittingRefinement) {
        handleProposalFailure(failure)
        return
      }

      const uncertain =
        submittingInstruction &&
        (
          !(failure instanceof ApiError) ||
          failure.status === 0 ||
          failure.status >= 500 ||
          (
            failure.status >= 200 &&
            failure.status < 300
          )
        )

      if (uncertain) {
        setInstructionUncertain(true)

        setError(
          'The proposal outcome could not be confirmed. Do not resend the same instruction until its status has been checked.',
        )
      } else {
        setError(
          failure instanceof Error
            ? failure.message
            : 'Something went wrong. Please try again.',
        )
      }
    } finally {
      sending.current = false
      setBusy(false)
      setActivity('')
    }
  }

  return (
    <div className="app-shell">
      <header className="app-header">
        <div className="brand">
          <NexusLogo size={30} />

          <span className="brand-name">
            NexusPilot <span>AX</span>
          </span>
        </div>

        <div className="header-controls">
          {(inConversation || error) && (
            <button
              type="button"
              className="new-chat-button"
              aria-label="New chat"
              onClick={resetConversation}
              disabled={busy}
            >
              <Plus size={17} />
              <span>New chat</span>
            </button>
          )}

          <div
            className="theme-control"
            role="group"
            aria-label="Appearance"
          >
            {themeOptions.map((option) => {
              const Icon = option.icon

              return (
                <button
                  key={option.value}
                  type="button"
                  className={
                    'theme-button' +
                    (theme === option.value
                      ? ' active'
                      : '')
                  }
                  aria-label={option.label}
                  aria-pressed={
                    theme === option.value
                  }
                  title={option.label}
                  onClick={() =>
                    setTheme(option.value)
                  }
                >
                  <Icon
                    size={17}
                    strokeWidth={1.7}
                  />
                </button>
              )
            })}
          </div>
        </div>
      </header>

      <main
        className={
          'workspace' +
          (inConversation ? ' has-conversation' : '')
        }
      >
        <section
          className="welcome"
          aria-label="NexusPilot workspace"
        >
          {!inConversation && (
            <>
              <div className="welcome-logo">
                <NexusLogo size={58} />
              </div>

              <div className="welcome-copy">
                <h1>
                  What can we accomplish today?
                </h1>

                <p>
                  Understand information.
                  Turn intentions into actions.
                </p>
              </div>
            </>
          )}

          {source && (
            <SourceViewer
              key={
                source.documentId + ':' +
                source.versionId + ':' +
                source.contentSha256
              }
              source={source}
              disabled={busy}
            >
              {source.url
                ? <Globe size={20} />
                : <FileText size={20} />}

              <div>
                <span className="eyebrow">
                  Active source · Version {source.versionNumber}
                </span>

                <strong>{source.name}</strong>
              </div>

              {revisionEligible && (
                <div className="source-revision-controls">
                  <input
                    ref={revisionInput}
                    type="file"
                    accept=".txt,.pdf"
                    aria-label="Revised document"
                    hidden
                    disabled={busy || revisionNeedsCheck}
                    onChange={(event) => {
                      const file = event.target.files?.[0]
                      event.target.value = ''

                      if (file) void reviseSource(file)
                    }}
                  />

                  {!revisionNeedsCheck && (
                    <button
                      type="button"
                      className="source-action-button"
                      disabled={busy}
                      onClick={() => {
                        if (source.url) {
                          void reviseSource()
                        } else {
                          revisionInput.current?.click()
                        }
                      }}
                    >
                      {source.url
                        ? 'Refresh source'
                        : 'Upload revised document'}
                    </button>
                  )}

                  {revisionNeedsCheck && (
                    <button
                      type="button"
                      className="source-action-button"
                      disabled={busy}
                      onClick={() => void checkSourceRevision()}
                    >
                      Check latest source
                    </button>
                  )}
                </div>
              )}

              {!proposal && (
                <button
                  type="button"
                  className="source-action-button"
                  disabled={busy || Boolean(message.trim())}
                  onClick={() =>
                    void sendMessage(
                      'Schedule this event on my calendar.',
                    )
                  }
                >
                  <CalendarDays size={16} />
                  {previousAction
                    ? 'Prepare rescheduling proposal'
                    : 'Prepare calendar proposal'}
                </button>
              )}
            </SourceViewer>
          )}

          {inConversation && (
            <div
              className="conversation"
              role="log"
              aria-label="Conversation"
              aria-live="polite"
              aria-busy={busy}
            >
              {messages.map((entry) => (
                <article
                  key={entry.id}
                  className={
                    'message-row ' + entry.role
                  }
                >
                  {entry.role === 'assistant' && (
                    <div className="assistant-label">
                      <NexusLogo size={23} />
                      <strong>NexusPilot</strong>
                    </div>
                  )}

                  <div className="message-content">
                    {entry.content}
                  </div>

                  {entry.evidence &&
                    entry.evidence.length > 0 && (
                      <details className="evidence-panel">
                        <summary>
                          <FileText size={16} />

                          Supporting evidence
                          ({entry.evidence.length})
                        </summary>

                        {entry.evidence.map(
                          (evidence, index) => (
                            <blockquote key={index}>
                              {evidence.quote}
                            </blockquote>
                          ),
                        )}

                        {entry.source && (
                          <div className="evidence-source">
                            {entry.source.source_name}
                            {' · '}
                            Version {entry.source.version_number}
                          </div>
                        )}

                        {!entry.source &&
                          entry.evidenceLabel && (
                            <div className="evidence-source">
                              {entry.evidenceLabel}
                            </div>
                          )}

                        {entry.source?.url_source &&
                          entry.source.url_source.final_url
                            .startsWith('https://') && (
                            <a
                              href={
                                entry.source.url_source.final_url
                              }
                              target="_blank"
                              rel="noopener noreferrer"
                            >
                              Open original source
                            </a>
                          )}
                      </details>
                    )}

                  {entry.proposal && (
                    <ProposalPreview
                      proposal={entry.proposal}
                      isCurrent={
                        proposal?.id === entry.proposal.id
                      }
                      disabled={busy || proposalUncertain || revisionNeedsCheck}
                      uncertain={proposalUncertain}
                      onDecision={(decision) =>
                        void decideProposal(decision)
                      }
                    />
                  )}
                </article>
              ))}

              {proposal?.status === 'approved' && (
                <section
                  className="execution-panel"
                  aria-label="Calendar execution"
                >
                  <div className="execution-heading">
                    <CalendarDays size={22} />
                    <div>
                      <span className="eyebrow">
                        Authorized action
                      </span>
                      <strong>Calendar execution</strong>
                    </div>
                  </div>

                  <p className="execution-description">
                    Demo calendar — no real calendar is modified.
                  </p>

                  <div
                    className="execution-state"
                    role="status"
                  >
                    <ShieldCheck size={18} />
                    <span>
                      {executionNeedsCheck
                        ? 'Last confirmed status: '
                        : ''}
                      {execution
                        ? {
                            queued: 'Queued — awaiting dispatch',
                            dispatching: 'Dispatch in progress',
                            uncertain: 'Outcome uncertain — verification required',
                            reconciling: 'Reconciling outcome',
                            succeeded: 'Execution succeeded — recorded outcome verified',
                            failed: 'Execution failed',
                            canceled: 'Execution canceled',
                            needs_review: 'Manual review required',
                          }[execution.status]
                        : executionNeedsCheck
                          ? 'No confirmed execution record'
                          : 'Ready for execution'}
                    </span>
                  </div>

                  {execution && (
                    <div className="execution-record">
                      <div>
                        Attempts: {execution.attempt_count}
                      </div>

                      {execution.last_error_code && (
                        <div>
                          Error: {execution.last_error_code}
                        </div>
                      )}

                      <details>
                        <summary>
                          Technical execution details
                        </summary>

                        {execution.external_event_id && (
                          <div>
                            Calendar event ID:
                            <code>
                              {execution.external_event_id}
                            </code>
                          </div>
                        )}

                        <div>
                          Execution reference:
                          <code>{execution.id}</code>
                        </div>
                      </details>
                    </div>
                  )}

                  <div className="execution-actions">
                    {!executionNeedsCheck &&
                      (
                        !execution ||
                        execution.status === 'queued'
                      ) && (
                        <button
                          type="button"
                          className="approve-button"
                          disabled={busy || proposalUncertain || revisionNeedsCheck}
                          onClick={() =>
                            void runExecution('execute')
                          }
                        >
                          Execute calendar action
                        </button>
                      )}

                    <button
                      type="button"
                      className="reject-button"
                      disabled={busy || proposalUncertain || revisionNeedsCheck}
                      onClick={() =>
                        void runExecution('check')
                      }
                    >
                      Check execution status
                    </button>

                    {!executionNeedsCheck &&
                      execution &&
                      [
                        'uncertain',
                        'dispatching',
                        'reconciling',
                      ].includes(execution.status) && (
                        <button
                          type="button"
                          className="reject-button"
                          disabled={busy || proposalUncertain || revisionNeedsCheck}
                          onClick={() =>
                            void runExecution('reconcile')
                          }
                        >
                          Reconcile outcome
                        </button>
                      )}

                    {!executionNeedsCheck &&
                      execution?.status === 'uncertain' && (
                        <button
                          type="button"
                          className="reject-button"
                          disabled={busy || proposalUncertain || revisionNeedsCheck}
                          onClick={() =>
                            void runExecution('retry')
                          }
                        >
                          Verify and retry
                        </button>
                      )}
                  </div>
                </section>
              )}

              {busy && (
                <div className="activity">
                  <LoaderCircle
                    size={18}
                    className="spinner"
                  />

                  <span>{activity}</span>
                </div>
              )}

              <div ref={conversationEnd} />
            </div>
          )}

          {error && (
            <div
              className="workspace-error"
              role="alert"
            >
              {error}
            </div>
          )}

          {proposalUncertain && (
            <div className="proposal-recovery">
              <p>
                Check the stored proposal before
                attempting another action.
              </p>

              <button
                type="button"
                className="reject-button"
                disabled={busy}
                onClick={() => void checkProposalStatus()}
              >
                Check proposal status
              </button>
            </div>
          )}

          <form
            className="composer"
            onSubmit={(event) => {
              event.preventDefault()
              void sendMessage()
            }}
          >
            {attachment && (
              <div className="attachment-chip">
                <FileText size={18} />
                <span>{attachment.name}</span>

                <button
                  type="button"
                  className="icon-button"
                  aria-label="Remove attachment"
                  disabled={busy}
                  onClick={() =>
                    setAttachment(null)
                  }
                >
                  <X size={15} />
                </button>
              </div>
            )}

            {showLink && (
              <div className="link-field">
                <Link2 size={18} />

                <input
                  ref={linkInput}
                  type="url"
                  value={sourceUrl}
                  aria-label="Source URL"
                  placeholder="https://..."
                  disabled={busy}
                  onChange={(event) =>
                    setSourceUrl(event.target.value)
                  }
                />

                <button
                  type="button"
                  className="icon-button"
                  aria-label="Remove source link"
                  disabled={busy}
                  onClick={() => {
                    setSourceUrl('')
                    setShowLink(false)
                  }}
                >
                  <X size={17} />
                </button>
              </div>
            )}

            <textarea
              ref={composer}
              value={message}
              onChange={(event) =>
                setMessage(event.target.value)
              }
              onKeyDown={(event) => {
                if (
                  event.key === 'Enter' &&
                  !event.shiftKey &&
                  !event.nativeEvent.isComposing
                ) {
                  event.preventDefault()
                  void sendMessage()
                }
              }}
              aria-label="Your message"
              placeholder={
                proposal
                  ? proposal.status === 'pending_approval' &&
                    proposal.payload.action_type === 'update_calendar_event'
                    ? 'Review the revised event and record your decision.'
                    : proposal.status === 'pending_approval'
                    ? 'Adjust the duration, e.g. make it 90 minutes…'
                    : revisionNeedsCheck
                      ? 'Check the latest source before continuing.'
                      : revisionEligible
                        ? 'Use the source controls to revise your event.'
                        : 'Decision recorded. Start a new chat to continue.'
                  : source
                    ? 'Ask a follow-up question…'
                    : 'Attach a source or describe a calendar event…'
              }
              disabled={
                busy ||
                Boolean(
                  proposal &&
                  (
                    proposal.status !== 'pending_approval' ||
                    proposal.payload.action_type === 'update_calendar_event'
                  )
                ) ||
                revisionNeedsCheck ||
                proposalUncertain ||
                instructionUncertain
              }
              rows={inConversation ? 1 : 3}
              maxLength={proposal ? 400 : 4000}
            />

            <div className="composer-toolbar">
              <div className="composer-tools">
                <input
                  ref={fileInput}
                  type="file"
                  accept=".pdf,.txt"
                  hidden
                  disabled={!canChooseSource}
                  onChange={(event) => {
                    const file =
                      event.target.files?.[0]

                    if (file) {
                      setAttachment(file)
                      setShowLink(false)
                      setSourceUrl('')
                    }

                    event.target.value = ''
                  }}
                />

                <button
                  type="button"
                  className="tool-button"
                  disabled={!canChooseSource}
                  onClick={selectDocument}
                  aria-label="Attach a document"
                >
                  <Paperclip size={19} strokeWidth={1.7} />
                  <span>Attach</span>
                </button>

                <button
                  type="button"
                  className="tool-button"
                  disabled={!canChooseSource}
                  onClick={openLinkInput}
                  aria-label="Add a source link"
                >
                  <Link2 size={19} strokeWidth={1.7} />
                  <span>Link</span>
                </button>
              </div>

              <button
                type="submit"
                className="send-button"
                aria-label="Send message"
                disabled={!canSend}
              >
                {busy
                  ? <LoaderCircle size={20} className="spinner" />
                  : <ArrowUp size={21} strokeWidth={2} />}
              </button>
            </div>
          </form>

          {!inConversation && (
            <div className="suggestion-grid">
              <button
                type="button"
                className="suggestion"
                onClick={selectDocument}
                disabled={!canChooseSource}
              >
                <FileText size={21} strokeWidth={1.6} />

                <span>
                  <strong>Understand a document</strong>
                  <small>Extract what matters.</small>
                </span>
              </button>

              <button
                type="button"
                className="suggestion"
                onClick={openLinkInput}
                disabled={!canChooseSource}
              >
                <Globe size={21} strokeWidth={1.6} />

                <span>
                  <strong>Explore a link</strong>
                  <small>Understand public sources.</small>
                </span>
              </button>

              <button
                type="button"
                className="suggestion"
                onClick={planEvent}
                disabled={busy || instructionUncertain}
              >
                <CalendarDays size={21} strokeWidth={1.6} />

                <span>
                  <strong>Plan an event</strong>
                  <small>Turn plans into actions.</small>
                </span>
              </button>
            </div>
          )}

          <p className="workspace-note">
            {source
              ? 'Answers are grounded in your selected source.'
              : 'Document intelligence and calendar planning'}
          </p>
        </section>
      </main>

      <footer className="app-footer">
        <span className="tagline">
          From intent to verified execution.
        </span>

        <span className="creator">
          A product by{' '}
          <strong>Anil Dharmavaram</strong>
        </span>
      </footer>
    </div>
  )
}

export default App
