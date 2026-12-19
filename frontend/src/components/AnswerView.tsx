import { lazy, Suspense, useId } from 'react'
import { useReadAloud } from '../speech'
import { formatBasis, formatDate, formatMetric, scopeLabels, STATE_LABEL } from '../format'
import type { Answer, AnswerStatus, Evidence, ResultMetric, ToolRequest } from '../types'
import { DataTable } from './DataTable'
import { InvestmentForm } from './InvestmentForm'
import { SectionList } from './SectionList'
import { ThresholdForm } from './ThresholdForm'

// Loaded with the first chart, so the page itself starts without the chart library.
const Chart = lazy(() => import('./Chart'))

const STATUS_NOTE: Partial<Record<AnswerStatus, string>> = {
  partial: 'This answer is partial: some of the data it needs is missing.',
  insufficient_data: 'There is not enough data to answer this question.',
  clarification: 'More detail is needed. Reply below to continue.',
  unsupported: 'This kind of question is not supported yet.',
}

interface Props {
  answer: Answer
  failed: boolean
  sending: boolean
  onAsk: (message: string, toolRequest?: ToolRequest) => void
}

export function AnswerView({ answer, failed, sending, onAsk }: Props) {
  const tableTitleId = useId()
  const { result } = answer
  const statusNote = STATUS_NOTE[answer.status]

  return (
    <>
      {!failed && <p className="answer-text">{answer.text}</p>}
      {!failed && <ReadAloud text={answer.text} />}
      {statusNote && <p className="status-note">{statusNote}</p>}

      {result && (
        <>
          <dl className="scope" aria-label="Scope">
            {scopeLabels(result.scope).map(([label, value]) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
          <ThresholdForm
            // A new answer may use another threshold; start from its own value.
            key={answer.run_id}
            result={result}
            sending={sending}
            onAsk={onAsk}
          />
          {result.metrics.length > 0 && (
            <section>
              <h3>Key figures</h3>
              <dl className="metrics">
                {result.metrics.map((metric) => (
                  <Metric key={metric.metric_id} metric={metric} />
                ))}
              </dl>
            </section>
          )}
          {result.chart && result.table.rows.length > 0 && (
            <Suspense fallback={<p className="muted">Loading the chart</p>}>
              <Chart spec={result.chart} table={result.table} tableTitleId={tableTitleId} />
            </Suspense>
          )}
          {result.table.columns.length > 0 && (
            <section>
              <h3 id={tableTitleId}>{result.title}</h3>
              <DataTable table={result.table} labelledBy={tableTitleId} />
            </section>
          )}
          <InvestmentForm key={`${answer.run_id}-investment`} result={result} sending={sending} onAsk={onAsk} />
          {/* Runs saved before sections existed have none. */}
          <SectionList sections={result.sections ?? []} />
          <TextList title="Assumptions" items={result.assumptions} />
          <TextList title="Limitations" items={result.limitations} />
          {result.evidence.length > 0 && (
            <section>
              <h3>Sources</h3>
              <ul className="sources">
                {result.evidence.map((e) => (
                  <Source key={e.id} evidence={e} />
                ))}
              </ul>
            </section>
          )}
        </>
      )}

      <footer className="provenance">
        <p>
          {answer.text_source === 'deterministic'
            ? 'The wording comes from fixed rules, not from a language model.'
            : 'The figures come from the calculation. A language model added the explanation after them, and it was checked to contain no figures, comparisons or causes of its own.'}
        </p>
        {answer.notes.map((note) => (
          <p key={note}>{note}</p>
        ))}
        {answer.snapshot_id && <p>Data snapshot {answer.snapshot_id}</p>}
      </footer>
    </>
  )
}

function ReadAloud({ text }: { text: string }) {
  const { supported, reading, start, stop } = useReadAloud(text)
  if (!supported) return null
  return (
    <button type="button" className="read-aloud" onClick={reading ? stop : start}>
      {reading ? 'Stop reading' : 'Read aloud'}
    </button>
  )
}

function Metric({ metric }: { metric: ResultMetric }) {
  const basis = formatBasis(metric)
  return (
    <div>
      <dt>{metric.label}</dt>
      <dd>
        <span className="metric-value">{formatMetric(metric)}</span>
        {basis && <span>{basis}</span>}
        {/* A missing value already reads as "Not available". */}
        {metric.state !== 'missing' && <span>{STATE_LABEL[metric.state]}</span>}
        {metric.caveats.map((caveat) => (
          <span key={caveat}>{caveat}</span>
        ))}
      </dd>
    </div>
  )
}

function TextList({ title, items }: { title: string; items: string[] }) {
  if (items.length === 0) return null
  return (
    <section>
      <h3>{title}</h3>
      <ul>
        {items.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
    </section>
  )
}

function Source({ evidence: e }: { evidence: Evidence }) {
  // Only web links become links; any other scheme is shown as plain text.
  const isWeb = /^https?:\/\//i.test(e.source_url)
  return (
    <li>
      {isWeb ? (
        <a href={e.source_url} target="_blank" rel="noreferrer">
          {e.title}
        </a>
      ) : (
        e.title
      )}
      <span className="muted">
        Version {e.dataset_version}, retrieved {formatDate(e.retrieved_at)}
      </span>
      <span className="muted">{e.locator}</span>
    </li>
  )
}
