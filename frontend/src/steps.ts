import type { RunEvent } from './types'

export interface Step {
  id: string
  label: string
  state: 'running' | 'done' | 'failed'
  durationMs: number | null
  detail: string | null
}

const count = (value: unknown) => (typeof value === 'number' ? value.toLocaleString('en-US') : null)

function llmDetail(payload: RunEvent['payload']): string | null {
  const parts: string[] = []
  if (typeof payload?.model === 'string') parts.push(payload.model)
  // Unknown token counts are null and are left out rather than shown as 0.
  const input = count(payload?.input_tokens)
  const output = count(payload?.output_tokens)
  if (input !== null) parts.push(`${input} tokens in`)
  if (output !== null) parts.push(`${output} tokens out`)
  return parts.join(', ') || null
}

const SINGLE: Record<string, string> = {
  'request.started': 'Question received',
  'context.resolved': 'Earlier messages read',
  'plan.created': 'Calculation chosen',
  'answer.validated': 'Answer checked',
}

/** Folds started/completed pairs into one row each. */
export function toSteps(events: RunEvent[]): Step[] {
  const steps: Step[] = []
  const open = new Map<string, Step>()
  let calculated = false

  for (const e of events) {
    const [family, phase] = e.event_type.split('.')
    if (family === 'llm' || family === 'tool') {
      let step = open.get(family)
      if (!step || phase === 'started') {
        step = {
          id: e.event_id,
          label:
            family === 'tool'
              ? 'Calculation'
              : calculated
                ? 'Language model writes the answer'
                : 'Language model reads the question',
          state: 'running',
          durationMs: null,
          detail: null,
        }
        steps.push(step)
        open.set(family, step)
      }
      if (phase !== 'started') {
        step.state = phase === 'failed' ? 'failed' : 'done'
        step.durationMs = e.duration_ms
        open.delete(family)
        if (family === 'tool') calculated = true
      }
      if (family === 'llm') step.detail = llmDetail(e.payload) ?? step.detail
    } else if (SINGLE[e.event_type]) {
      steps.push({
        id: e.event_id,
        label: SINGLE[e.event_type],
        state: e.status === 'failed' ? 'failed' : 'done',
        durationMs: e.duration_ms,
        detail: null,
      })
    }
  }
  return steps
}

/** What the run is doing now, in plain words. */
export function progressText(events: RunEvent[]): string {
  const calculated = events.some((e) => e.event_type === 'tool.completed')
  switch (events.at(-1)?.event_type) {
    case undefined:
      return 'Starting'
    case 'plan.created':
    case 'tool.started':
      return 'Calculating'
    case 'tool.completed':
    case 'tool.failed':
      return 'Writing the answer'
    case 'answer.validated':
    case 'request.completed':
    case 'request.failed':
      return 'Loading the answer'
    default:
      return calculated ? 'Writing the answer' : 'Understanding the question'
  }
}
