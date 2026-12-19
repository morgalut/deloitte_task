import { ExampleList } from './ExampleList'

export function EmptyState({ disabled, onAsk }: { disabled: boolean; onAsk: (question: string) => void }) {
  return (
    <section className="hero" aria-labelledby="empty-title">
      <h2 id="empty-title">Ask a question about US airports</h2>
      <p>Each answer lists the airports and period it covers, its assumptions and its sources.</p>
      <ExampleList disabled={disabled} onAsk={onAsk} />
    </section>
  )
}
