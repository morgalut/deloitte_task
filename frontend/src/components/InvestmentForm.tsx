import { useId, useState, type FormEvent } from 'react'
import { fullYear, toNumber } from '../format'
import type { Investment, ToolRequest, ToolResult } from '../types'

// The same limits as domain/investment.py.
const FIELDS: { key: keyof Investment; label: string; min: number; max: number; whole?: boolean }[] = [
  { key: 'fee_usd', label: 'Fee per passenger, US$', min: 0.01, max: 4.5 },
  { key: 'years', label: 'Years to repay', min: 5, max: 30, whole: true },
  { key: 'interest_percent', label: 'Interest rate, %', min: 0, max: 15 },
  { key: 'growth_percent', label: 'Share of FAA growth, %', min: 10, max: 150 },
]

interface Props {
  result: ToolResult
  sending: boolean
  onAsk: (message: string, toolRequest: ToolRequest) => void
}

/** Reruns a ranking with other assumptions for the fee-funded project size. The score does not change. */
export function InvestmentForm({ result, sending, onAsk }: Props) {
  const id = useId()
  const { parameters } = result.scope
  const [values, setValues] = useState(() =>
    Object.fromEntries(FIELDS.map((f) => [f.key, String(parameters[f.key] ?? '')])),
  )
  const [error, setError] = useState<{ key: string; text: string } | null>(null)

  const year = fullYear(result.scope)
  const region = parameters.region
  // Rankings saved before this calculation existed have no assumptions to change.
  const complete = FIELDS.every((f) => toNumber(parameters[f.key]) !== null)
  if (result.tool !== 'rank' || year === null || typeof region !== 'string' || !complete) return null

  const submit = (event: FormEvent) => {
    event.preventDefault()
    for (const f of FIELDS) {
      const n = toNumber(values[f.key].trim())
      if (n === null || n < f.min || n > f.max || (f.whole && !Number.isInteger(n))) {
        setError({ key: f.key, text: `${f.label}: enter a ${f.whole ? 'whole ' : ''}number from ${f.min} to ${f.max}.` })
        return
      }
    }
    const investment = Object.fromEntries(FIELDS.map((f) => [f.key, Number(values[f.key])])) as unknown as Investment
    if (FIELDS.every((f) => investment[f.key] === toNumber(parameters[f.key]))) {
      setError({ key: '', text: 'This answer already uses these values.' })
      return
    }
    setError(null)
    onAsk(
      `Rank the airports of ${region} for ${year}, with a $${investment.fee_usd.toFixed(2)} passenger fee over ${investment.years} years at ${investment.interest_percent}% interest and ${investment.growth_percent}% of the FAA growth.`,
      { tool: 'rank', args: { region, year, investment } },
    )
  }

  return (
    <form className="threshold assumptions" onSubmit={submit} noValidate aria-label="Project size assumptions">
      <p className="section-note">
        Change the assumptions for the project size that extra passenger fees could repay. The score stays the same.
      </p>
      <div>
        {FIELDS.map((f) => (
          <label key={f.key}>
            {f.label}
            <input
              type="text"
              inputMode="decimal"
              autoComplete="off"
              value={values[f.key]}
              onChange={(e) => {
                setValues({ ...values, [f.key]: e.target.value })
                setError(null)
              }}
              aria-invalid={error?.key === f.key}
              aria-describedby={error?.key === f.key ? `${id}-error` : undefined}
            />
          </label>
        ))}
        <button type="submit" disabled={sending}>
          Recalculate
        </button>
      </div>
      {error && (
        <p id={`${id}-error`} className="error-text" role="alert">
          {error.text}
        </p>
      )}
    </form>
  )
}
