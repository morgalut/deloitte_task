import type { Coverage, Partition, Table } from './types'

const SOURCES: Record<string, string> = {
  BTS_T100: 'BTS T-100: traffic by route',
  BTS_ONTIME: 'BTS On-Time: delays',
  DATASF_PAX: 'DataSF: monthly passengers',
  FAA_TAF: 'FAA airport forecast',
}

const month = new Intl.DateTimeFormat('en-US', { month: 'short', year: 'numeric', timeZone: 'UTC' })
const monthIndex = (date: string) => Number(date.slice(0, 4)) * 12 + Number(date.slice(5, 7)) - 1
const monthText = (index: number) => month.format(new Date(Date.UTC(Math.floor(index / 12), index % 12)))

/** The states or airport a file covers. T-100 files are named "AK-2025"; others list the states they kept. */
function places(source: string, p: Partition): string[] {
  if (source === 'BTS_T100') return [p.key.split('-')[0]]
  if (source === 'DATASF_PAX') return [p.key]
  return p.scope ? p.scope.split('+') : ['All loaded states']
}

/** Months covered, with a break wherever one is missing. */
function periods(partitions: Partition[]): string {
  const months = new Set<number>()
  for (const p of partitions) {
    if (!p.first || !p.last) continue
    for (let m = monthIndex(p.first); m <= monthIndex(p.last); m++) months.add(m)
  }
  if (months.size === 0) return partitions.map((p) => `${p.key} edition`).join(', ')
  const spans: [number, number][] = []
  for (const m of [...months].sort((a, b) => a - b)) {
    const last = spans.at(-1)
    if (last && m === last[1] + 1) last[1] = m
    else spans.push([m, m])
  }
  return spans.map(([a, b]) => (a === b ? monthText(a) : `${monthText(a)} to ${monthText(b)}`)).join(', ')
}

/** One row per source and period. States with a different period get a row of their own, so a gap shows. */
export function coverageTable(coverage: Coverage): Table {
  const rows = Object.entries(coverage.sources ?? {}).flatMap(([source, { partitions }]) => {
    const byPlace = new Map<string, Partition[]>()
    for (const p of partitions) {
      for (const place of places(source, p)) byPlace.set(place, [...(byPlace.get(place) ?? []), p])
    }
    const groups = new Map<string, string[]>()
    for (const [place, files] of byPlace) {
      const period = periods(files)
      groups.set(period, [...(groups.get(period) ?? []), place])
    }
    return [...groups].map(([period, covered]) => ({
      source: SOURCES[source] ?? source,
      covers: covered.sort().join(', '),
      period,
      rows: partitions
        .filter((p) => places(source, p).some((place) => covered.includes(place)))
        .reduce((sum, p) => sum + p.rows, 0),
    }))
  })
  return {
    columns: [
      { key: 'source', label: 'Source', kind: 'text' },
      { key: 'covers', label: 'Covers', kind: 'text' },
      { key: 'period', label: 'Period', kind: 'text' },
      { key: 'rows', label: 'Rows', kind: 'count' },
    ],
    rows,
  }
}
