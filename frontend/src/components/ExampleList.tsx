import { useId } from 'react'
import { EXAMPLE_QUESTIONS } from '../questions'

interface Props {
  disabled: boolean
  onAsk: (question: string) => void
}

export function ExampleList({ disabled, onAsk }: Props) {
  const titleId = useId()
  return (
    <>
      <h3 id={titleId}>Example questions</h3>
      <ul className="examples" aria-labelledby={titleId}>
        {EXAMPLE_QUESTIONS.map((question) => (
          <li key={question}>
            <button type="button" disabled={disabled} onClick={() => onAsk(question)}>
              {question}
            </button>
          </li>
        ))}
      </ul>
    </>
  )
}
