import type { FormEvent, KeyboardEvent } from 'react'

interface Props {
  draft: string
  onDraft: (text: string) => void
  sending: boolean
  onSend: (message: string) => void
  error: Error | null
  failedMessage: string | null
  onRetry: () => void
}

export function Composer({ draft, onDraft, sending, onSend, error, failedMessage, onRetry }: Props) {
  const message = draft.trim()

  const submit = (event?: FormEvent) => {
    event?.preventDefault()
    if (message && !sending) onSend(message)
  }

  const onKeyDown = (event: KeyboardEvent) => {
    // While an input method is composing, Enter confirms the word instead of sending.
    if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return
    event.preventDefault()
    submit()
  }

  return (
    <div className="composer">
      {error && (
        <div className="notice notice-error" role="alert">
          <p>
            <strong>{error.message}</strong> This question was not sent: “{failedMessage}”
          </p>
          <button type="button" onClick={onRetry}>
            Try again
          </button>
        </div>
      )}
      <form onSubmit={submit}>
        <label htmlFor="question">Your question</label>
        <div className="composer-row">
          <textarea
            id="question"
            rows={1}
            maxLength={2000}
            value={draft}
            onChange={(e) => onDraft(e.target.value)}
            onKeyDown={onKeyDown}
            aria-describedby="question-hint"
          />
          <button type="submit" className="primary" disabled={!message || sending}>
            {sending ? 'Sending' : 'Send'}
          </button>
        </div>
        <p id="question-hint" className="muted small">
          Enter sends. Shift+Enter adds a line.
        </p>
      </form>
    </div>
  )
}
