import type { ToolRequest } from './types'

/** Each example with the calculation it stands for, so that it also works without the language model. */
const EXAMPLES: [question: string, request: ToolRequest][] = [
  [
    'What is the percentage of long haul flights out of Anchorage airport?',
    { tool: 'long_haul', args: { airport: 'ANC', year: 2025, threshold_miles: 3000 } },
  ],
  [
    'Compare LA and Santa Ana airport congestion levels.',
    { tool: 'compare', args: { airports: ['LAX', 'SNA'], year: 2025 } },
  ],
  [
    'Which airports in New England are strong candidates for terminal expansion?',
    { tool: 'rank', args: { region: 'New England', year: 2025 } },
  ],
  [
    'What is the unmet flight demand in SFO airport and why?',
    { tool: 'demand', args: { airport: 'SFO', year: 2025 } },
  ],
  ['Forecast SFO passengers for the next 12 months.', { tool: 'forecast', args: { airport: 'SFO', horizon: 12 } }],
  [
    'Which New England airports had the highest share of delayed departures?',
    {
      tool: 'query',
      args: { subject: 'delays', dimensions: ['airport'], metrics: ['delay_rate'], region: 'New England', year: 2025 },
    },
  ],
]

export const EXAMPLE_QUESTIONS = EXAMPLES.map(([question]) => question)

const REQUESTS = new Map(EXAMPLES)

export const exampleRequest = (question: string): ToolRequest | undefined => REQUESTS.get(question.trim())
