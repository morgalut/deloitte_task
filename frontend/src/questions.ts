import type { ToolRequest } from './types'

export const ANCHORAGE_QUESTION =
  'What is the percentage of long haul flights out of Anchorage airport?'

/** Lets the Anchorage example run without a language model. */
export const ANCHORAGE_REQUEST: ToolRequest = {
  tool: 'long_haul',
  args: { airport: 'ANC', year: 2025, threshold_miles: 3000 },
}

export const EXAMPLE_QUESTIONS = [
  ANCHORAGE_QUESTION,
  'Compare LA and Santa Ana airport congestion levels.',
  'Which airports in New England are strong candidates for terminal expansion?',
  'What is the unmet flight demand in SFO airport and why?',
]
