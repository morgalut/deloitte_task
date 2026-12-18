import { useId } from 'react'
import type { Section } from '../types'
import { DataTable } from './DataTable'

/** Further tables below the main one. Each stands on its own and is never merged with it. */
export function SectionList({ sections }: { sections: Section[] }) {
  // A section with neither rows nor a note has nothing to say.
  const shown = sections.filter((s) => s.table.rows.length > 0 || s.note)
  if (shown.length === 0) return null
  return (
    <div className="section-list">
      {shown.map((section, i) => (
        <SectionView key={`${i}-${section.title}`} section={section} />
      ))}
    </div>
  )
}

function SectionView({ section }: { section: Section }) {
  const titleId = useId()
  const hasRows = section.table.rows.length > 0 && section.table.columns.length > 0
  return (
    // Not a named region itself: the table's scroll box already is one, with the same name.
    <section>
      <h3 id={titleId}>{section.title}</h3>
      {section.note && <p className="section-note">{section.note}</p>}
      {hasRows && <DataTable table={section.table} labelledBy={titleId} />}
    </section>
  )
}
