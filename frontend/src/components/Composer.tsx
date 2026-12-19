import type { FormEvent, KeyboardEvent } from 'react'
import { useDictation } from '../speech'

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
  // The words are only written into the box, so a misheard airport can be corrected before sending.
  const voice = useDictation((text) => onDraft([message, text].filter(Boolean).join(' ')))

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
          {voice.supported && (
            <button type="button" onClick={voice.listening ? voice.stop : voice.start} aria-pressed={voice.listening}>
              {voice.listening ? 'Stop' : 'Speak'}
            </button>
          )}
          <button type="submit" className="primary" disabled={!message || sending}>
            {sending ? 'Sending' : 'Send'}
          </button>
        </div>
        <p id="question-hint" className="muted small">
          Enter sends. Shift+Enter adds a line.
          {voice.supported && ' Some browsers send speech to their own online service.'}
        </p>
        <p role="status" className={voice.problem ? 'error-text' : 'muted small'}>
          {voice.listening ? 'Listening. Check the text before you send it.' : voice.problem}
        </p>
      </form>
    </div>
  )
}
