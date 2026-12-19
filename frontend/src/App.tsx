import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { ApiError, createRun, createSession, getDataStatus, getMessages } from './api'
import { Composer } from './components/Composer'
import { DataCoverage } from './components/DataCoverage'
import { EmptyState } from './components/EmptyState'
import { RunView } from './components/RunView'
import { formatDate } from './format'
import { exampleRequest } from './questions'
import { loadSessionId, saveSessionId } from './session'
import type { Run, RunRequest, ToolRequest } from './types'

const RECHECK_MS = 10_000

const newKey = () =>
  // randomUUID exists only on https and localhost.
  crypto.randomUUID?.() ??
  Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, '0')).join('')

const isNotFound = (error: unknown) => error instanceof ApiError && error.status === 404

async function startRun(sessionId: string | null, request: RunRequest) {
  if (sessionId) {
    try {
      return { sessionId, created: await createRun(sessionId, request) }
    } catch (error) {
      if (!isNotFound(error)) throw error
      // The server no longer knows this session: continue in a new one.
    }
  }
  const { session_id } = await createSession()
  return { sessionId: session_id, created: await createRun(session_id, request) }
}

export default function App() {
  const queryClient = useQueryClient()
  const [sessionId, setSessionId] = useState(loadSessionId)
  const [sessionLost, setSessionLost] = useState(false)
  const [draft, setDraft] = useState('')
  const [announcement, setAnnouncement] = useState('')

  // Lets "Ask again" repeat a direct calculation. Kept only while the page is open.
  const toolRequests = useRef(new Map<string, ToolRequest>())

  const changeSession = (id: string | null) => {
    saveSessionId(id)
    setSessionId(id)
  }

  const status = useQuery({
    queryKey: ['status'],
    queryFn: getDataStatus,
    refetchInterval: (q) => (q.state.status === 'error' ? RECHECK_MS : false),
  })

  const history = useQuery({
    queryKey: ['messages', sessionId],
    queryFn: async () => {
      try {
        return await getMessages(sessionId!)
      } catch (error) {
        if (!isNotFound(error)) throw error
        // The server no longer knows this session; the next question starts a new one.
        changeSession(null)
        setSessionLost(true)
        return []
      }
    },
    enabled: sessionId !== null,
    staleTime: Infinity,
    refetchInterval: (q) => (q.state.status === 'error' ? RECHECK_MS : false),
  })

  const send = useMutation({
    mutationFn: (request: RunRequest) => startRun(sessionId, request),
    onSuccess: ({ sessionId: usedSession, created }, request) => {
      const run: Run = {
        run_id: created.run_id,
        session_id: usedSession,
        question: request.message,
        state: created.state,
        answer: null,
        started_at: new Date().toISOString(),
        finished_at: null,
      }
      if (request.tool_request) toolRequests.current.set(run.run_id, request.tool_request)
      const key = ['messages', usedSession]
      if (usedSession !== sessionId) {
        if (sessionId) setSessionLost(true)
        queryClient.setQueryData<Run[]>(key, [run])
        changeSession(usedSession)
      } else if (queryClient.getQueryData<Run[]>(key)) {
        queryClient.setQueryData<Run[]>(key, (runs) => [
          ...(runs ?? []).filter((r) => r.run_id !== run.run_id),
          run,
        ])
      } else {
        // The history never loaded; fetch all of it rather than show only this question.
        void queryClient.invalidateQueries({ queryKey: key })
      }
      setDraft((text) => (text.trim() === request.message ? '' : text))
    },
  })

  const modelOffline = status.data?.model_available === false

  const ask = (message: string, toolRequest?: ToolRequest) => {
    if (send.isPending) return
    // Without a model, an example still runs its calculation directly, also when it is typed.
    if (!toolRequest && modelOffline) toolRequest = exampleRequest(message)
    send.mutate({
      message,
      idempotency_key: newKey(),
      ...(toolRequest ? { tool_request: toolRequest } : {}),
    })
  }

  const askAgain = (run: Run) => ask(run.question, toolRequests.current.get(run.run_id))

  // The server makes the session when the first question is sent. Text typed but not sent is kept.
  const startNewSession = () => {
    changeSession(null)
    setSessionLost(false)
    send.reset()
    setAnnouncement('New session started.')
    document.querySelector('textarea')?.focus()
  }

  const runs = history.data ?? []
  const loadingHistory = sessionId !== null && history.isPending
  const historyFailed = history.isError && !history.data
  const loadError = status.error ?? (historyFailed ? history.error : null)

  const retryLoading = () => {
    if (status.isError) void status.refetch()
    if (historyFailed) void history.refetch()
  }

  return (
    <div className="page">
      <header className="header">
        <h1>Airport intelligence</h1>
        <p>
          {status.isPending
            ? 'Checking the data'
            : !status.data
              ? 'Data status unknown'
              : status.data.snapshot_id === null
                ? 'No flight data loaded'
                : status.data.created_at
                  ? `Data loaded ${formatDate(status.data.created_at)}`
                  : 'Data loaded'}
        </p>
        {sessionId !== null && (
          <button type="button" onClick={startNewSession} disabled={send.isPending}>
            New session
          </button>
        )}
      </header>

      <main className="main">
        {status.data?.coverage && <DataCoverage coverage={status.data.coverage} />}
        {loadError && !send.isError && (
          <div className="notice" role="alert">
            <p>
              <strong>{loadError.message}</strong>{' '}
              {historyFailed
                ? 'Your conversation is saved and will load when the server answers.'
                : 'Questions cannot be answered until it responds.'}
            </p>
            <button type="button" onClick={retryLoading} disabled={status.isFetching || history.isFetching}>
              Try again
            </button>
          </div>
        )}
        {status.data?.snapshot_id === null && (
          <div className="notice">
            <p>
              <strong>No flight data is loaded.</strong> You can send a question, but it cannot be answered
              with figures until a dataset has been loaded on the server.
            </p>
          </div>
        )}
        {modelOffline && (
          <div className="notice">
            <p>
              <strong>The language model is not available.</strong> The example questions and the mileage
              threshold still work because they run the calculation directly. Other questions cannot be
              understood.
            </p>
          </div>
        )}
        {sessionLost && (
          <div className="notice" role="status">
            <p>The earlier conversation is no longer on the server, so a new one was started.</p>
          </div>
        )}

        {loadingHistory ? (
          <p className="muted" role="status">
            Loading the conversation
          </p>
        ) : runs.length > 0 ? (
          runs.map((run, i) => (
            <RunView
              key={run.run_id}
              initial={run}
              sending={send.isPending}
              last={i === runs.length - 1}
              modelOffline={modelOffline}
              onAsk={ask}
              onAskAgain={askAgain}
              onAnnounce={setAnnouncement}
            />
          ))
        ) : (
          !historyFailed && <EmptyState disabled={send.isPending} onAsk={ask} />
        )}
      </main>

      <Composer
        draft={draft}
        onDraft={setDraft}
        sending={send.isPending}
        onSend={ask}
        error={send.error}
        failedMessage={send.isError ? send.variables.message : null}
        onRetry={() => send.variables && send.mutate(send.variables)}
      />

      <div className="visually-hidden" aria-live="polite" data-testid="announcer">
        {announcement}
      </div>
    </div>
  )
}
