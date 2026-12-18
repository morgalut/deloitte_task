import { EXAMPLE_QUESTIONS } from '../questions'

export function EmptyState({ disabled, onAsk }: { disabled: boolean; onAsk: (question: string) => void }) {
  return (
    <section aria-labelledby="empty-title">
      <h2 id="empty-title">Ask a question about US airports</h2>
      <p>Each answer lists the airports and period it covers, its assumptions and its sources.</p>
      <h3 id="examples-title">Example questions</h3>
      <ul className="examples" aria-labelledby="examples-title">
        {EXAMPLE_QUESTIONS.map((question) => (
          <li key={question}>
            <button type="button" disabled={disabled} onClick={() => onAsk(question)}>
              {question}
            </button>
          </li>
        ))}
      </ul>
    </section>
  )
}
