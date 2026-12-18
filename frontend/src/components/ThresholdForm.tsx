import { useId, useState, type FormEvent } from 'react'
import { formatValue, fullYear, toNumber } from '../format'
import type { ToolRequest, ToolResult } from '../types'

const MIN = 1
const MAX = 12_000

interface Props {
  result: ToolResult
  sending: boolean
  onAsk: (message: string, toolRequest: ToolRequest) => void
}

/** Reruns a long-haul answer with another mileage threshold, for the same airport and year. */
export function ThresholdForm({ result, sending, onAsk }: Props) {
  const inputId = useId()
  const errorId = useId()
  const current = toNumber(result.scope.parameters.threshold_miles)
  const [value, setValue] = useState(String(current ?? ''))
  const [error, setError] = useState<string | null>(null)

  const year = fullYear(result.scope)
  const airport = result.scope.airports[0]?.match(/\b[A-Z][A-Z0-9]{2}\b/)?.[0]
  // The rerun takes one airport and one calendar year; without both there is nothing to rerun.
  if (result.tool !== 'long_haul' || result.scope.airports.length !== 1 || !airport || year === null) {
    return null
  }

  const submit = (event: FormEvent) => {
    event.preventDefault()
    const miles = Number(value)
    if (!value.trim() || !Number.isInteger(miles) || miles < MIN || miles > MAX) {
      setError('Enter a whole number from 1 to 12,000.')
      return
    }
    if (miles === current) {
      setError(`This answer already uses ${formatValue(miles, 'count')} miles.`)
      return
    }
    setError(null)
    onAsk(
      `What is the percentage of long haul flights out of ${airport} in ${year}, with a threshold of ${formatValue(miles, 'count')} miles?`,
      { tool: 'long_haul', args: { airport, year, threshold_miles: miles } },
    )
  }

  return (
    <form className="threshold" onSubmit={submit} noValidate>
      <label htmlFor={inputId}>Long-haul threshold in miles</label>
      <div>
        <input
          id={inputId}
          type="text"
          inputMode="numeric"
          autoComplete="off"
          value={value}
          onChange={(e) => {
            setValue(e.target.value)
            setError(null)
          }}
          aria-invalid={error !== null}
          aria-describedby={error ? errorId : undefined}
        />
        <button type="submit" disabled={sending}>
          Recalculate
        </button>
      </div>
      {error && (
        <p id={errorId} className="error-text" role="alert">
          {error}
        </p>
      )}
    </form>
  )
}
