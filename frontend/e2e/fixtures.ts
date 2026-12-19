// Invented figures for interface tests only. They are not real airport statistics.
import type { Page, Route } from '@playwright/test'
import type { Answer, DataStatus, Run, RunEvent, RunRequest, ToolResult } from '../src/types.ts'

export const SESSION = 'session-1'
export const ANCHORAGE = 'What is the percentage of long haul flights out of Anchorage airport?'

const START = '2026-12-17T10:00:00Z'
const END = '2026-12-17T10:00:01.400Z'

export function longHaulResult(threshold = 3000): ToolResult {
  return {
    tool: 'long_haul',
    status: 'ok',
    title: 'Departures by distance band',
    summary: `Test summary at ${threshold} miles.`,
    scope: {
      airports: ['ANC'],
      start: '2025-01-01',
      end_exclusive: '2026-01-01',
      direction: 'outbound',
      service: 'scheduled_pax',
      parameters: { threshold_miles: threshold },
    },
    metrics: [
      {
        metric_id: 'long_haul_share',
        label: 'Long-haul share of departures',
        value: '0.1234',
        unit: 'fraction',
        numerator: '1234',
        denominator: '10000',
        state: 'observed',
        evidence_ids: ['e1'],
        caveats: [],
      },
      {
        metric_id: 'median_distance',
        label: 'Median distance',
        value: null,
        unit: 'miles',
        numerator: null,
        denominator: null,
        state: 'missing',
        evidence_ids: [],
        caveats: ['Not reported in the selected data.'],
      },
    ],
    table: {
      columns: [
        { key: 'band', label: 'Distance band', kind: 'text' },
        { key: 'departures', label: 'Departures', kind: 'count' },
        { key: 'share', label: 'Share of departures', kind: 'percent' },
        { key: 'carriers', label: 'Carriers reporting', kind: 'count' },
      ],
      rows: [
        { band: 'Under 1,000 miles', departures: 5200, share: 0.52, carriers: 9 },
        { band: '1,000 to 2,999 miles', departures: 3566, share: 0.3566, carriers: 7 },
        { band: '3,000 miles or more', departures: 1234, share: 0.1234, carriers: 4 },
        { band: 'Distance not reported', departures: null, share: null, carriers: 2 },
      ],
    },
    sections: [],
    chart: { type: 'bar', title: 'Share of departures by distance', x: 'band', y: ['share'], kind: 'percent' },
    assumptions: [`A flight is long haul when its route is ${threshold} miles or longer.`],
    limitations: ['Foreign carriers report on a different schedule, so recent months can change.'],
    evidence: [
      {
        id: 'e1',
        source_id: 'bts_t100',
        title: 'T-100 segment data (test fixture)',
        source_url: 'https://www.transtats.bts.gov/',
        dataset_version: '2025-12',
        retrieved_at: '2026-12-01T08:00:00Z',
        locator: 'Origin ANC, year 2025',
      },
      {
        id: 'e2',
        source_id: 'bad',
        title: 'Source with an unsafe address',
        source_url: 'javascript:alert(1)',
        dataset_version: '1',
        retrieved_at: '2026-12-01',
        locator: 'None',
      },
    ],
  }
}

export function answer(runId: string, over: Partial<Answer> = {}): Answer {
  return {
    run_id: runId,
    session_id: SESSION,
    snapshot_id: 'snapshot-1',
    status: 'ok',
    text: 'In 2025, 12.3% of scheduled passenger departures from Anchorage flew 3,000 miles or more.',
    text_source: 'deterministic',
    notes: ['AI wording unavailable: no Gemini key'],
    result: longHaulResult(),
    ...over,
  }
}

export function run(runId: string, question: string, over: Partial<Run> = {}): Run {
  return {
    run_id: runId,
    session_id: SESSION,
    question,
    state: 'COMPLETED',
    answer: answer(runId),
    started_at: START,
    finished_at: END,
    ...over,
  }
}

export function events(runId: string, types: [string, number | null, Record<string, unknown>?][]): RunEvent[] {
  return types.map(([event_type, duration_ms, payload], i) => ({
    event_id: `${runId}-${i + 1}`,
    run_id: runId,
    sequence: i + 1,
    event_type,
    stage: event_type.split('.')[0],
    status: event_type.endsWith('failed') ? 'failed' : 'ok',
    ts: START,
    duration_ms,
    payload: payload ?? {},
  }))
}

export const fullEvents = (runId: string) =>
  events(runId, [
    ['request.started', null],
    ['context.resolved', 4],
    ['llm.started', null, { model: 'test-model', input_tokens: null, output_tokens: null }],
    ['llm.completed', 640, { model: 'test-model', input_tokens: 1204, output_tokens: 88 }],
    ['plan.created', 2],
    ['tool.started', null],
    ['tool.completed', 310],
    ['answer.validated', 3],
    ['request.completed', 1400],
  ])

export const sse = (list: RunEvent[], retryMs = 100) =>
  `retry: ${retryMs}\n\n: heartbeat\n\n` +
  list.map((e) => `id: ${e.sequence}\nevent: run_event\ndata: ${JSON.stringify(e)}\n\n`).join('')

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })

/** A small in-memory backend. Tests change its fields to change behaviour. */
export class FakeBackend {
  down = false
  status: DataStatus = {
    snapshot_id: 'snapshot-1',
    created_at: '2026-12-01T09:00:00Z',
    coverage: {},
    model_available: true,
  }
  sessionLost = false
  sessionsCreated = 0
  runs: Run[] = []
  requests: RunRequest[] = []
  streamCalls = 0

  /** The finished run for a request. */
  finish = (runId: string, request: RunRequest): Run => run(runId, request.message)
  /** The event-stream body for the nth connection (from 1). */
  stream = (runId: string, _call: number): string => sse(fullEvents(runId))
  /** Whether GET /api/runs/{id} reports the run as finished. */
  isFinished = () => true

  async install(page: Page) {
    // Only the API: a wider pattern would also catch Vite's own /src/api.ts.
    await page.route(
      (url) => url.pathname.startsWith('/api/'),
      async (route) => {
        if (this.down) return route.abort('connectionrefused')
        const request = route.request()
        const path = new URL(request.url()).pathname.slice('/api'.length)
        const method = request.method()

        if (path === '/data/status') return json(route, this.status)
        if (path === '/sessions' && method === 'POST') {
          this.sessionsCreated += 1
          this.sessionLost = false
          return json(route, { session_id: SESSION }, 201)
        }
        if (path.endsWith('/messages')) {
          return this.sessionLost
            ? json(route, { detail: 'Unknown session' }, 404)
            : json(route, { messages: this.runs })
        }
        if (path.endsWith('/runs') && method === 'POST') {
          if (this.sessionLost) return json(route, { detail: 'Unknown session' }, 404)
          const body = request.postDataJSON() as RunRequest
          this.requests.push(body)
          const runId = `run-${this.requests.length}`
          this.runs.push(this.finish(runId, body))
          return json(route, { run_id: runId, state: 'STARTED' }, 202)
        }
        const [, , runId, tail] = path.split('/')
        if (tail === 'events') {
          this.streamCalls += 1
          return route.fulfill({ contentType: 'text/event-stream', body: this.stream(runId, this.streamCalls) })
        }
        const found = this.runs.find((r) => r.run_id === runId)
        if (!found) return json(route, { detail: 'Unknown run' }, 404)
        return json(
          route,
          this.isFinished() ? found : { ...found, state: 'RUNNING', answer: null, finished_at: null },
        )
      },
    )
  }
}

export const RANK_QUESTION = 'Which New England airports should expand first?'

/** A ranking with further tables below the main one, shaped like the rank tool's result. */
export function rankResult(): ToolResult {
  return {
    ...longHaulResult(),
    tool: 'rank',
    title: 'Four-indicator ranking',
    summary: 'Test ranking.',
    scope: {
      airports: ['BGR', 'PVD', 'ACK'],
      start: '2025-01-01',
      end_exclusive: '2026-01-01',
      direction: 'outbound',
      service: 'scheduled_pax',
      parameters: { region: 'New England' },
    },
    metrics: [],
    table: {
      columns: [
        { key: 'rank', label: 'Rank', kind: 'count' },
        { key: 'airport', label: 'Airport', kind: 'text' },
        { key: 'score', label: 'Score', kind: 'number' },
      ],
      rows: [
        { rank: 1, airport: 'BGR', score: 71.5 },
        { rank: 2, airport: 'PVD', score: 64.25 },
      ],
    },
    chart: null,
    sections: [
      {
        title: 'Two-indicator ranking of every eligible airport',
        note: 'A separate ranking: its scores cannot be compared with the table above.',
        table: {
          columns: [
            { key: 'rank', label: 'Rank', kind: 'count' },
            { key: 'airport', label: 'Airport', kind: 'text' },
            { key: 'growth', label: 'Passenger growth', kind: 'percent' },
            { key: 'passengers', label: 'Departing passengers', kind: 'count' },
            { key: 'points', label: 'Points: passenger growth', kind: 'number' },
          ],
          rows: [
            { rank: 1, airport: 'ACK', growth: 0.0812, passengers: 146247, points: 50 },
            { rank: 2, airport: 'BGR', growth: null, passengers: 301200, points: 12.5 },
          ],
        },
      },
      {
        title: 'Legal and operating limits',
        note: null,
        table: {
          columns: [
            { key: 'airport', label: 'Airport', kind: 'text' },
            { key: 'limit', label: 'Limit', kind: 'text' },
            { key: 'quote', label: 'Source text', kind: 'text' },
          ],
          rows: [
            {
              airport: 'BGR',
              limit: 'Daily departures cap',
              quote:
                'An invented, deliberately long quotation used only to check that long source text wraps inside its own table and never widens the page.',
            },
          ],
        },
      },
      {
        title: 'Expansion feasibility',
        note: 'Insufficient data for every airport: no loaded source has terminal capacity.',
        table: {
          columns: [
            { key: 'airport', label: 'Airport', kind: 'text' },
            { key: 'status', label: 'Feasibility', kind: 'text' },
          ],
          rows: [],
        },
      },
      {
        title: 'A section with nothing to show',
        note: null,
        table: { columns: [], rows: [] },
      },
    ],
  }
}

/** A demand result whose FAA growth is a forecast rate in "fraction per year". */
export function forecastResult(): ToolResult {
  return {
    ...longHaulResult(),
    tool: 'demand',
    title: 'Demand and service shortfall at SFO',
    summary: 'Test demand.',
    metrics: [
      {
        metric_id: 'faa_forecast_growth',
        label: 'FAA forecast passenger growth per year',
        value: '0.0371',
        unit: 'fraction per year',
        numerator: null,
        denominator: null,
        state: 'forecast',
        evidence_ids: [],
        caveats: ['FAA forecast of enplanements, fiscal 2025 to 2030.'],
      },
    ],
  }
}
