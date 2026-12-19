// Mirrors docs/api-contract.md and src/airport_intel/domain/{answer,contracts}.py.
// Decimals arrive as strings.

export type Cell = string | number | null
export type Direction = 'outbound' | 'inbound' | 'both'
export type MetricState = 'observed' | 'estimated' | 'forecast' | 'scenario' | 'missing'
export type ValueKind = 'count' | 'percent' | 'number' // percent values are fractions in [0, 1]

export interface ResultMetric {
  metric_id: string
  label: string
  value: string | null
  unit: string
  numerator: string | null
  denominator: string | null
  state: MetricState
  evidence_ids: string[]
  caveats: string[]
}

export interface Column {
  key: string
  label: string
  kind: 'text' | ValueKind
}

export interface Table {
  columns: Column[]
  rows: Record<string, Cell>[]
}

/** A further table below the main one, e.g. a second ranking or sourced facts. */
export interface Section {
  title: string
  note: string | null
  table: Table
}

export interface ChartSpec {
  type: 'bar' | 'line'
  title: string
  x: string
  y: string[]
  kind: ValueKind
}

export interface ScopeView {
  airports: string[]
  start: string
  end_exclusive: string
  direction: Direction
  service: string
  parameters: Record<string, Cell>
}

export interface Evidence {
  id: string
  source_id: string
  title: string
  source_url: string
  dataset_version: string
  retrieved_at: string
  locator: string
}

export interface ToolResult {
  tool: 'long_haul' | 'compare' | 'rank' | 'demand' | 'forecast' | 'query'
  status: 'ok' | 'partial' | 'insufficient_data'
  title: string
  summary: string
  scope: ScopeView
  metrics: ResultMetric[]
  table: Table
  sections: Section[]
  chart: ChartSpec | null
  assumptions: string[]
  limitations: string[]
  evidence: Evidence[]
}

export type AnswerStatus =
  | 'ok'
  | 'partial'
  | 'insufficient_data'
  | 'clarification'
  | 'unsupported'
  | 'error'

export interface Answer {
  run_id: string
  session_id: string
  snapshot_id: string | null
  status: AnswerStatus
  text: string
  text_source: 'model' | 'deterministic'
  notes: string[]
  result: ToolResult | null
}

export type RunState = 'STARTED' | 'RUNNING' | 'COMPLETED' | 'PARTIAL' | 'FAILED'

export interface Run {
  run_id: string
  session_id: string
  question: string
  state: RunState
  answer: Answer | null
  started_at: string
  finished_at: string | null
}

/** Assumptions for the project size that fees of extra passengers could repay. */
export interface Investment {
  fee_usd: number
  years: number
  interest_percent: number
  growth_percent: number
}

export type ToolRequest =
  | { tool: 'long_haul'; args: { airport: string; year: number; threshold_miles: number } }
  | { tool: 'compare'; args: { airports: string[]; year: number } }
  | { tool: 'rank'; args: { region: string; year: number; investment?: Investment } }
  | { tool: 'demand'; args: { airport: string; year: number } }
  | { tool: 'forecast'; args: { airport: string; horizon: number } }
  | { tool: 'query'; args: { subject: string; dimensions: string[]; metrics: string[]; region: string; year: number } }

export interface RunRequest {
  message: string
  idempotency_key: string
  tool_request?: ToolRequest
}

export interface RunCreated {
  run_id: string
  state: RunState
}

export interface Partition {
  key: string
  rows: number
  first: string | null
  last: string | null
  /** The states kept when loading, "AK+CA"; empty or absent when the file was not filtered. */
  scope?: string
}

export interface Coverage {
  sources?: Record<string, { rows: number; rejected: number; partitions: Partition[] }>
  gaps?: string[]
}

export interface DataStatus {
  snapshot_id: string | null
  created_at: string | null
  coverage: Coverage | null
  model_available: boolean
}

export interface RunEvent {
  event_id: string
  run_id: string
  sequence: number
  event_type: string
  stage: string | null
  status: string | null
  ts: string
  duration_ms: number | null
  payload: Record<string, unknown> | null
}
