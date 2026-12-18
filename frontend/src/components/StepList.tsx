import { formatDuration } from '../format'
import type { Step } from '../steps'
import type { Run } from '../types'

interface Props {
  run: Run
  steps: Step[]
  loading: boolean
  unavailable: boolean
  onToggle: (open: boolean) => void
}

export function StepList({ run, steps, loading, unavailable, onToggle }: Props) {
  const total = run.finished_at ? Date.parse(run.finished_at) - Date.parse(run.started_at) : NaN

  return (
    <details className="steps" onToggle={(e) => onToggle(e.currentTarget.open)}>
      <summary>
        Steps taken
        {total >= 0 && `, ${formatDuration(total)} in total`}
      </summary>
      {loading && <p className="muted">Loading the steps</p>}
      {unavailable && <p className="muted">The steps could not be loaded. Trying again.</p>}
      {steps.length > 0 && (
        <ol>
          {steps.map((step) => (
            <li key={step.id}>
              <span>
                {step.label}
                {step.state === 'failed' && ', failed'}
                {step.detail && <span className="muted"> ({step.detail})</span>}
              </span>
              <span className="muted number">
                {step.state === 'running'
                  ? run.finished_at
                    ? ''
                    : 'Running'
                  : step.durationMs !== null && formatDuration(step.durationMs)}
              </span>
            </li>
          ))}
        </ol>
      )}
    </details>
  )
}
