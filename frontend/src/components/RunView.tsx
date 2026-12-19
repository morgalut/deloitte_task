import { useQuery } from '@tanstack/react-query'
import { useEffect, useId, useRef, useState } from 'react'
import { ApiError, getRun } from '../api'
import { exampleRequest } from '../questions'
import { progressText, toSteps } from '../steps'
import type { Run, ToolRequest } from '../types'
import { useRunEvents } from '../useRunEvents'
import { AnswerView } from './AnswerView'
import { ExampleList } from './ExampleList'
import { StepList } from './StepList'

const isFinished = (run: Run) => run.state !== 'STARTED' && run.state !== 'RUNNING'

interface Props {
  initial: Run
  sending: boolean
  /** The newest question, which is the one that may offer the examples. */
  last: boolean
  modelOffline: boolean
  onAsk: (message: string, toolRequest?: ToolRequest) => void
  onAskAgain: (run: Run) => void
  onAnnounce: (text: string) => void
}

export function RunView({ initial, sending, last, modelOffline, onAsk, onAskAgain, onAnnounce }: Props) {
  const headingId = useId()
  const section = useRef<HTMLElement>(null)
  const [stepsOpen, setStepsOpen] = useState(false)

  // The event stream reports progress. The run is also polled, so a lost stream cannot hide an answer.
  const query = useQuery({
    queryKey: ['run', initial.run_id],
    queryFn: () => getRun(initial.run_id),
    initialData: initial,
    enabled: !isFinished(initial),
    refetchInterval: (q) => {
      if (q.state.data && isFinished(q.state.data)) return false
      if (q.state.error instanceof ApiError && q.state.error.status === 404) return false
      return 5_000
    },
  })
  const run = query.data
  const gone = query.error instanceof ApiError && query.error.status === 404
  const finished = isFinished(run)
  const active = !finished && !gone

  // A finished run loads its stored events only when its step list is opened.
  const { events, connected } = useRunEvents(run.run_id, active || stepsOpen)

  const lastType = events.at(-1)?.event_type
  const streamEnded = lastType === 'request.completed' || lastType === 'request.failed'
  const { refetch } = query
  useEffect(() => {
    if (!streamEnded || !active) return
    void refetch()
    // The answer may be stored a moment after the last event.
    const timer = window.setInterval(() => void refetch(), 1000)
    return () => window.clearInterval(timer)
  }, [streamEnded, active, refetch])

  useEffect(() => {
    if (!isFinished(initial)) section.current?.scrollIntoView({ block: 'start' })
  }, [initial])

  const waiting = useRef(!isFinished(initial))
  useEffect(() => {
    if (!finished || !waiting.current) return
    waiting.current = false
    onAnnounce(
      run.state === 'FAILED'
        ? `The question could not be answered. ${run.answer?.text ?? ''}`
        : `Answer ready. ${run.answer?.text ?? ''}`,
    )
    // Bring the question to the top, unless the reader has scrolled elsewhere.
    const top = section.current?.getBoundingClientRect().top ?? -1
    if (top >= 0 && top < window.innerHeight) section.current?.scrollIntoView({ block: 'start' })
  }, [finished, run, onAnnounce])

  const steps = toSteps(events)
  // The server answers with status "error" when the model could not read the question, and points to the
  // examples. They skip the model here, because it has just failed.
  const offerExamples =
    last && finished && run.state !== 'FAILED' && (modelOffline || run.answer?.status === 'error')

  return (
    <article className="run" ref={section} aria-labelledby={headingId}>
      <h2 id={headingId}>{run.question}</h2>

      {active && (
        <p className="progress" role="status">
          {connected ? progressText(events) : 'Connection lost. Reconnecting'}
        </p>
      )}
      {gone && <p>This question is no longer on the server, so its answer cannot be shown.</p>}

      {finished && run.state === 'FAILED' && (
        <div className="notice notice-error">
          <p>
            <strong>The question could not be answered because the run failed.</strong>{' '}
            {run.answer?.text ?? 'The server gave no further detail.'}
          </p>
          <button type="button" disabled={sending} onClick={() => onAskAgain(run)}>
            Ask again
          </button>
        </div>
      )}
      {finished && run.state !== 'FAILED' && !run.answer && <p>The run finished without an answer.</p>}
      {finished && run.answer && (
        <AnswerView answer={run.answer} failed={run.state === 'FAILED'} sending={sending} onAsk={onAsk} />
      )}

      {!gone && (
        <StepList
          run={run}
          steps={steps}
          loading={stepsOpen && events.length === 0 && connected}
          unavailable={stepsOpen && events.length === 0 && !connected}
          onToggle={setStepsOpen}
        />
      )}
      {offerExamples && (
        <ExampleList disabled={sending} onAsk={(question) => onAsk(question, exampleRequest(question))} />
      )}
    </article>
  )
}
