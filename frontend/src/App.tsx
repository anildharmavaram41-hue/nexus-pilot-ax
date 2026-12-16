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
  submitURL,
  uploadDocument,
} from './api'

import type {
  CalendarProposal,
  ChatEvidence,
  ChatMessage,
  ChatResponse,
} from './api'

import './App.css'
import './Conversation.css'

type Theme = 'light' | 'dark' | 'system'

interface ActiveSource {
  documentId: string
  versionId: string
  versionNumber: number
  name: string
  url?: string
}

interface ConversationMessage extends ChatMessage {
  id: number
  evidence?: ChatEvidence[]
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
}: {
  proposal: CalendarProposal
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
            Calendar proposal
          </span>
          <h3>{event.title}</h3>
        </div>
      </div>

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
          <dd>{event.duration_minutes} minutes</dd>
        </div>
      </dl>

      <div className="proposal-status">
        <ShieldCheck size={18} />
        <span>
          Pending approval — not executed
        </span>
      </div>

      <p className="proposal-note">
        Approval and execution controls will
        be connected in the next integration.
      </p>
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

  const canSend =
    !busy &&
    !proposal &&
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
  }

  async function sendMessage() {
    if (!canSend || sending.current) return

    const hasLink = showLink && sourceUrl.trim()

    if (showLink && !hasLink) {
      setError('Please enter a source URL.')
      return
    }

    const question =
      message.trim() ||
      'What is this source about?'

    sending.current = true
    setBusy(true)
    setError('')

    let currentSource = source
    let submittingInstruction = false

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
          name: sourceUrl.trim(),
          url: sourceUrl.trim(),
        }

        setSource(currentSource)
        setShowLink(false)
        setSourceUrl('')
      }

      let reply: ConversationMessage

      if (currentSource) {
        setActivity('Understanding your question…')

        const result = await askSource(
          currentSource.versionId,
          question,
          messages,
        )

        if (
          result.source.document_version_id !==
          currentSource.versionId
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
      } else {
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
            <div className="active-source">
              {source.url
                ? <Globe size={20} />
                : <FileText size={20} />}

              <div>
                <span className="eyebrow">
                  Active source · Version {source.versionNumber}
                </span>

                <strong>{source.name}</strong>
              </div>
            </div>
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
                    />
                  )}
                </article>
              ))}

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
                  ? 'Proposal created. Start a new chat to continue.'
                  : source
                    ? 'Ask a follow-up question…'
                    : 'Attach a source or describe a calendar event…'
              }
              disabled={
                busy ||
                Boolean(proposal) ||
                instructionUncertain
              }
              rows={3}
              maxLength={4000}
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
