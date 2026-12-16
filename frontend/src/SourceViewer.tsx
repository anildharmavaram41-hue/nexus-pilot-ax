import { useState } from 'react'
import type { ReactNode } from 'react'
import { FileText, ShieldCheck } from 'lucide-react'

import { getDocumentVersion } from './api'

import type {
  DocumentVersionDetail,
  SourceVersionBinding,
} from './api'

interface SourceViewerProps {
  source: SourceVersionBinding & {
    name: string
  }

  disabled?: boolean
  children?: ReactNode
}

type ViewerState =
  | { status: 'closed' }
  | { status: 'loading' }
  | {
      status: 'ready'
      document: DocumentVersionDetail
    }
  | {
      status: 'error'
      message: string
    }

export default function SourceViewer({
  source,
  disabled = false,
  children,
}: SourceViewerProps) {
  const [state, setState] =
    useState<ViewerState>({
      status: 'closed',
    })

  async function loadSource() {
    if (
      disabled ||
      state.status === 'loading'
    ) return

    setState({ status: 'loading' })

    try {
      const document =
        await getDocumentVersion(source)

      setState({
        status: 'ready',
        document,
      })
    } catch (failure) {
      setState({
        status: 'error',
        message:
          failure instanceof Error
            ? failure.message
            : 'Could not retrieve the stored source.',
      })
    }
  }

  const expanded = state.status !== 'closed'

  return (
    <section className="source-viewer">
      <div className="active-source">
        {children}

        <button
        type="button"
        className="source-action-button"
        aria-expanded={expanded}
        disabled={
          disabled ||
          state.status === 'loading'
        }
        onClick={() => {
          if (expanded) {
            setState({ status: 'closed' })
          } else {
            void loadSource()
          }
        }}
      >
        <FileText size={16} />

        {expanded
          ? 'Close source'
          : 'View source'}
        </button>
      </div>

      {state.status === 'loading' && (
        <p role="status">
          Retrieving stored source…
        </p>
      )}

      {state.status === 'error' && (
        <div className="source-viewer-panel">
          <p role="alert">
            {state.message}
          </p>

          <button
            type="button"
            className="reject-button"
            disabled={disabled}
            onClick={() => void loadSource()}
          >
            Retry source retrieval
          </button>
        </div>
      )}

      {state.status === 'ready' && (
        <section
          className="source-viewer-panel"
          aria-label="Stored source text"
        >
          <div className="source-viewer-heading">
            <strong>Stored source text</strong>

            <span className="eyebrow">
              {source.name}
              {' · Version '}
              {state.document.version_number}
            </span>
          </div>

          <pre
            className="source-viewer-content"
            tabIndex={0}
            aria-label="Document content"
          >
            {state.document.content}
          </pre>

          <div className="source-integrity">
            <ShieldCheck size={16} />

            <span>
              Stored source integrity checked
            </span>
          </div>

          <p className="source-viewer-note">
            This is the stored text used by
            NexusPilot, not a reconstruction
            of the original document layout.
          </p>

          <details className="source-fingerprint">
            <summary>Source fingerprint</summary>

            <code>
              {state.document.content_sha256}
            </code>
          </details>
        </section>
      )}
    </section>
  )
}
