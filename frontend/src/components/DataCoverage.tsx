import { useId } from 'react'
import { coverageTable } from '../coverage'
import type { Coverage } from '../types'
import { DataTable } from './DataTable'

export function DataCoverage({ coverage }: { coverage: Coverage }) {
  const titleId = useId()
  const table = coverageTable(coverage)
  if (table.rows.length === 0) return null
  const rejected = Object.values(coverage.sources ?? {}).reduce((sum, s) => sum + s.rejected, 0)
  const gaps = coverage.gaps ?? []
  return (
    <details className="coverage">
      <summary id={titleId}>Which data is loaded</summary>
      <DataTable table={table} labelledBy={titleId} />
      <p className="muted small">
        {rejected === 0
          ? 'Every row passed the loading checks.'
          : `${rejected.toLocaleString('en-US')} rows failed the loading checks and were left out.`}
        {gaps.length > 0 && ` Missing: ${gaps.join('; ')}.`}
      </p>
    </details>
  )
}
