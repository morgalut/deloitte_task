// Voice through the browser's own speech features. Nothing here reaches this app's server.
import { useEffect, useRef, useState } from 'react'

// Not in TypeScript's DOM types; only the parts used here.
interface Recognition {
  lang: string
  onresult: ((event: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null
  onerror: ((event: { error: string }) => void) | null
  onend: (() => void) | null
  start(): void
  abort(): void
  stop(): void
}

function recognitionClass(): (new () => Recognition) | undefined {
  const w = window as unknown as Record<string, (new () => Recognition) | undefined>
  return w.SpeechRecognition ?? w.webkitSpeechRecognition
}

const PROBLEMS: Record<string, string> = {
  'not-allowed': 'The browser did not allow the microphone.',
  'service-not-allowed': 'The browser did not allow speech recognition.',
  'no-speech': 'No speech was heard. Please try again.',
  'audio-capture': 'No microphone was found.',
  network: 'The speech service of the browser could not be reached.',
}

/** Listens for one question. `onText` gets the words; nothing is sent. */
export function useDictation(onText: (text: string) => void) {
  const [listening, setListening] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)
  const active = useRef<Recognition | null>(null)
  useEffect(() => () => active.current?.abort(), [])

  const start = () => {
    const Recognition = recognitionClass()
    if (!Recognition || active.current) return
    if (!window.isSecureContext) {
      setProblem('The microphone works only on a secure address, one that starts with https.')
      return
    }
    const recognition = new Recognition()
    recognition.lang = 'en-US'
    recognition.onresult = (event) => onText(Array.from(event.results, (r) => r[0].transcript).join(' ').trim())
    recognition.onerror = ({ error }) => {
      if (error !== 'aborted') setProblem(PROBLEMS[error] ?? 'The speech could not be recognised.')
    }
    recognition.onend = () => {
      active.current = null
      setListening(false)
    }
    setProblem(null)
    active.current = recognition
    try {
      recognition.start()
      setListening(true)
    } catch {
      active.current = null
      setProblem('Listening could not be started.')
    }
  }
  return { supported: recognitionClass() !== undefined, listening, problem, start, stop: () => active.current?.stop() }
}

/** Reads one text aloud. Starting another one stops it. */
export function useReadAloud(text: string) {
  const [reading, setReading] = useState(false)
  const supported = 'speechSynthesis' in window
  const mine = useRef<SpeechSynthesisUtterance | null>(null)
  useEffect(
    () => () => {
      if (mine.current) window.speechSynthesis.cancel()
    },
    [],
  )

  const start = () => {
    window.speechSynthesis.cancel()
    const utterance = new SpeechSynthesisUtterance(text)
    utterance.lang = 'en-US'
    utterance.onend = utterance.onerror = () => {
      mine.current = null
      setReading(false)
    }
    mine.current = utterance
    setReading(true)
    window.speechSynthesis.speak(utterance)
  }
  return { supported, reading, start, stop: () => window.speechSynthesis.cancel() }
}
