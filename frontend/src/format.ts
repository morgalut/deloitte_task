import type { Cell, Column, Direction, MetricState, ResultMetric, ScopeView } from './types'

export const NOT_AVAILABLE = 'Not available'

const integer = new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 })
const decimal = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 })
const percent = new Intl.NumberFormat('en-US', {
  style: 'percent',
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
})

/** Decimals arrive as strings. Returns null for anything that is not a finite number. */
export function toNumber(value: Cell | undefined): number | null {
  if (value === null || value === undefined || value === '') return null
  const n = Number(value)
  return Number.isFinite(n) ? n : null
}

export function formatValue(value: Cell | undefined, kind: Column['kind']): string {
  if (value === null || value === undefined) return NOT_AVAILABLE
  const n = kind === 'text' ? null : toNumber(value)
  if (n === null) return String(value)
  if (kind === 'count') return integer.format(n)
  if (kind === 'number') return decimal.format(n)
  // A small share must not read as zero.
  if (n > 0 && n < 0.0005) return '<0.1%'
  return percent.format(n)
}

export function formatMetric(m: ResultMetric): string {
  if (m.value === null) return NOT_AVAILABLE
  if (m.unit === 'fraction') return formatValue(m.value, 'percent')
  // A rate such as 'fraction per year' reads as '3.7% per year'.
  if (m.unit.startsWith('fraction ')) return `${formatValue(m.value, 'percent')} ${m.unit.slice(9).replaceAll('_', ' ')}`
  return `${formatValue(m.value, 'number')} ${m.unit.replaceAll('_', ' ')}`.trim()
}

/** The two counts behind a ratio, so the reader can check it. */
export function formatBasis(m: ResultMetric): string | null {
  if (m.numerator === null || m.denominator === null) return null
  return `${formatValue(m.numerator, 'number')} of ${formatValue(m.denominator, 'number')}`
}

export const STATE_LABEL: Record<MetricState, string> = {
  observed: 'From reported data',
  estimated: 'Estimate',
  forecast: 'Forecast',
  scenario: 'Scenario',
  missing: 'Missing',
}

const DIRECTION: Record<Direction, string> = {
  outbound: 'Outbound',
  inbound: 'Inbound',
  both: 'Outbound and inbound',
}

const SERVICE: Record<string, string> = {
  scheduled_pax: 'Scheduled passenger',
  all_reported: 'All reported',
  scheduled_cargo: 'Scheduled cargo',
  pax_and_charter: 'Passenger and charter',
}

const PARAMETER: Record<string, string> = {
  fee_usd: 'Fee per passenger, US$',
  years: 'Years to repay',
  interest_percent: 'Interest rate, %',
  growth_percent: 'Share of FAA growth, %',
}

function sentence(key: string): string {
  const words = key.replaceAll('_', ' ')
  return words.charAt(0).toUpperCase() + words.slice(1)
}

// Scope dates have no time zone, so they are read and printed as UTC.
const DAY: Intl.DateTimeFormatOptions = { day: 'numeric', month: 'short', year: 'numeric' }
const utcDay = new Intl.DateTimeFormat('en-GB', { ...DAY, timeZone: 'UTC' })
const localDay = new Intl.DateTimeFormat('en-GB', DAY)

/** The calendar year a scope covers, or null when it is not exactly one. */
export function fullYear(scope: ScopeView): number | null {
  const year = Number(scope.start.slice(0, 4))
  return scope.start === `${year}-01-01` && scope.end_exclusive === `${year + 1}-01-01` ? year : null
}

function formatPeriod(scope: ScopeView): string {
  const year = fullYear(scope)
  if (year !== null) return `January to December ${year}`
  const last = new Date(scope.end_exclusive)
  last.setUTCDate(last.getUTCDate() - 1)
  return `${utcDay.format(new Date(scope.start))} to ${utcDay.format(last)}`
}

export function formatDate(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return (value.includes('T') ? localDay : utcDay).format(date)
}

export function scopeLabels(scope: ScopeView): [string, string][] {
  const airports: [string, string][] = [[scope.airports.length === 1 ? 'Airport' : 'Airports', scope.airports.join(', ')]]
  const labels: [string, string][] = [
    // A table over whole states names the states instead.
    ...(scope.airports.length > 0 ? airports : []),
    ['Period', formatPeriod(scope)],
    ['Direction', DIRECTION[scope.direction] ?? scope.direction],
    ['Service', SERVICE[scope.service] ?? sentence(scope.service)],
  ]
  for (const [key, value] of Object.entries(scope.parameters)) {
    if (key === 'query_id') continue // an internal reference
    if (key === 'threshold_miles') labels.push(['Threshold', `${formatValue(value, 'count')} miles`])
    else labels.push([PARAMETER[key] ?? sentence(key), typeof value === 'number' ? String(value) : formatValue(value, 'text')])
  }
  return labels
}

export function formatDuration(ms: number): string {
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`
}
