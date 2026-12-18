import { formatValue, NOT_AVAILABLE } from '../format'
import type { Table } from '../types'

export function DataTable({ table, labelledBy }: { table: Table; labelledBy: string }) {
  if (table.rows.length === 0) return <p>No rows matched this question.</p>

  return (
    // Focusable so a wide or long table can be scrolled with the keyboard.
    <div className="table-scroll" role="region" aria-labelledby={labelledBy} tabIndex={0}>
      <table aria-labelledby={labelledBy}>
        <thead>
          <tr>
            {table.columns.map((c) => (
              <th key={c.key} scope="col" className={c.kind === 'text' ? undefined : 'number'}>
                {c.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {table.rows.map((row, i) => (
            <tr key={i}>
              {table.columns.map((c) => {
                const text = formatValue(row[c.key], c.kind)
                const classes = [c.kind !== 'text' && 'number', text === NOT_AVAILABLE && 'muted']
                return (
                  <td key={c.key} className={classes.filter(Boolean).join(' ') || undefined}>
                    {text}
                  </td>
                )
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
