import { useEffect, useState } from 'react'
import { followRun } from './api'
import type { RunEvent } from './types'

/** Events of a run in order, without duplicates. Connects only while `enabled`. */
export function useRunEvents(runId: string, enabled: boolean) {
  const [events, setEvents] = useState<RunEvent[]>([])
  const [connected, setConnected] = useState(true)

  useEffect(() => {
    if (!enabled) return
    return followRun(runId, {
      connected: setConnected,
      event: (event) =>
        setEvents((seen) =>
          seen.some((e) => e.event_id === event.event_id)
            ? seen
            : [...seen, event].sort((a, b) => a.sequence - b.sequence),
        ),
    })
  }, [runId, enabled])

  return { events, connected }
}
