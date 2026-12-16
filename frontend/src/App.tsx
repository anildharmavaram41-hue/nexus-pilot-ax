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
  Monitor,
  Moon,
  Paperclip,
  Sun,
  X,
} from 'lucide-react'

import './App.css'

type Theme = 'light' | 'dark' | 'system'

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

function App() {
  const [theme, setTheme] = useState<Theme>(
    getInitialTheme,
  )

  const [message, setMessage] = useState('')
  const [attachment, setAttachment] =
    useState<File | null>(null)

  const [showLink, setShowLink] = useState(false)
  const [sourceUrl, setSourceUrl] = useState('')

  const fileInput = useRef<HTMLInputElement>(null)
  const composer = useRef<HTMLTextAreaElement>(null)
  const linkInput = useRef<HTMLInputElement>(null)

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

  function selectDocument() {
    fileInput.current?.click()
  }

  function openLinkInput() {
    setShowLink(true)
  }

  function planEvent() {
    setMessage('Schedule a meeting on ')
    composer.current?.focus()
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
      </header>

      <main className="workspace">
        <section
          className="welcome"
          aria-labelledby="welcome-title"
        >
          <div className="welcome-logo">
            <NexusLogo size={58} />
          </div>

          <div className="welcome-copy">
            <h1 id="welcome-title">
              What can we accomplish today?
            </h1>

            <p>
              Understand information.
              Turn intentions into actions.
            </p>
          </div>

          <div className="composer">
            {attachment && (
              <div className="attachment-chip">
                <FileText size={18} />

                <span>
                  {attachment.name}
                </span>

                <button
                  type="button"
                  className="icon-button"
                  aria-label="Remove attachment"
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
                  onChange={(event) =>
                    setSourceUrl(
                      event.target.value,
                    )
                  }
                />

                <button
                  type="button"
                  className="icon-button"
                  aria-label="Remove source link"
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
              aria-label="Your message"
              placeholder={
                'Ask a question or describe ' +
                'what you want to do...'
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
                  onClick={selectDocument}
                  aria-label="Attach a document"
                >
                  <Paperclip
                    size={19}
                    strokeWidth={1.7}
                  />
                  <span>Attach</span>
                </button>

                <button
                  type="button"
                  className="tool-button"
                  onClick={() => {
                    setAttachment(null)
                    openLinkInput()
                  }}
                  aria-label="Add a source link"
                >
                  <Link2
                    size={19}
                    strokeWidth={1.7}
                  />
                  <span>Link</span>
                </button>
              </div>

              <button
                type="button"
                className="send-button"
                aria-label="Send message"
                title="Live messaging will be connected next"
                disabled
              >
                <ArrowUp
                  size={21}
                  strokeWidth={2}
                />
              </button>
            </div>
          </div>

          <div className="suggestion-grid">
            <button
              type="button"
              className="suggestion"
              onClick={selectDocument}
            >
              <FileText
                size={21}
                strokeWidth={1.6}
              />

              <span>
                <strong>
                  Understand a document
                </strong>

                <small>
                  Extract what matters.
                </small>
              </span>
            </button>

            <button
              type="button"
              className="suggestion"
              onClick={() => {
                setAttachment(null)
                openLinkInput()
              }}
            >
              <Globe
                size={21}
                strokeWidth={1.6}
              />

              <span>
                <strong>Explore a link</strong>

                <small>
                  Understand public sources.
                </small>
              </span>
            </button>

            <button
              type="button"
              className="suggestion"
              onClick={planEvent}
            >
              <CalendarDays
                size={21}
                strokeWidth={1.6}
              />

              <span>
                <strong>Plan an event</strong>

                <small>
                  Turn plans into actions.
                </small>
              </span>
            </button>
          </div>

          <p className="workspace-note">
            Workspace preview · Live messaging
            integration pending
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
