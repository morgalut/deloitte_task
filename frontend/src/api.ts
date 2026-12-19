// The only module that talks to the backend.
import type { DataStatus, Run, RunCreated, RunEvent, RunRequest } from './types'

export class ApiError extends Error {
  /** null when no response came from the backend. */
  readonly status: number | null

  constructor(status: number | null, message: string) {
    super(message)
    this.status = status
  }

  get unreachable() {
    return this.status === null
  }
}

// Empty when the page and the backend share an address (Docker, development). Set when the page is built.
const BACKEND = (import.meta.env.VITE_API_URL ?? '').replace(/\/+$/, '')

const UNREACHABLE = 'The server could not be reached.'

function detailOf(body: string): string | null {
  try {
    const detail: unknown = JSON.parse(body).detail
    if (typeof detail === 'string') return detail
    // FastAPI validation errors are a list of {msg, loc}.
    if (Array.isArray(detail)) return detail.map((d) => String(d?.msg ?? '')).filter(Boolean).join('. ')
  } catch {
    // Not JSON.
  }
  return null
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  let body: string
  try {
    response = await fetch(`${BACKEND}/api${path}`, init)
    body = await response.text()
  } catch {
    throw new ApiError(null, UNREACHABLE)
  }
  if (!response.ok) {
    // A proxy in front of a stopped backend replies with 502, 504 or an empty 5xx.
    const fromProxy =
      response.status === 502 || response.status === 504 || (response.status >= 500 && !body.trim())
    if (fromProxy) throw new ApiError(null, UNREACHABLE)
    throw new ApiError(response.status, detailOf(body) || `The server returned error ${response.status}.`)
  }
  try {
    return JSON.parse(body) as T
  } catch {
    throw new ApiError(response.status, 'The server sent a reply this page could not read.')
  }
}

const post = (body?: unknown): RequestInit => ({
  method: 'POST',
  ...(body === undefined
    ? {}
    : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
})

const id = encodeURIComponent

export const createSession = () => request<{ session_id: string }>('/sessions', post())
export const createRun = (sessionId: string, run: RunRequest) =>
  request<RunCreated>(`/sessions/${id(sessionId)}/runs`, post(run))
export const getRun = (runId: string) => request<Run>(`/runs/${id(runId)}`)
export const getMessages = (sessionId: string) =>
  request<{ messages: Run[] }>(`/sessions/${id(sessionId)}/messages`).then((r) => r.messages)
export const getDataStatus = () => request<DataStatus>('/data/status')

const isLast = (e: RunEvent) =>
  e.event_type === 'request.completed' || e.event_type === 'request.failed'

/**
 * Follows a run's event stream until its last event. The browser resumes dropped connections itself
 * (with Last-Event-ID); when it gives up, this opens a new stream, which replays stored events, so
 * callers must drop duplicates by event_id.
 */
export function followRun(
  runId: string,
  on: { event: (e: RunEvent) => void; connected: (ok: boolean) => void },
): () => void {
  let source: EventSource
  let timer: number | undefined
  let attempts = 0

  const open = () => {
    source = new EventSource(`${BACKEND}/api/runs/${id(runId)}/events`)
    source.onopen = () => on.connected(true)
    source.addEventListener('run_event', (message) => {
      let event: RunEvent
      try {
        event = JSON.parse(message.data)
      } catch {
        return
      }
      attempts = 0
      on.event(event)
      if (isLast(event)) source.close()
    })
    source.onerror = () => {
      on.connected(false)
      if (source.readyState !== EventSource.CLOSED) return
      timer = window.setTimeout(open, Math.min(1000 * 2 ** attempts++, 15_000))
    }
  }
  open()

  return () => {
    window.clearTimeout(timer)
    source.close()
  }
}
