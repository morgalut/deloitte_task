import { expect, test, type Page } from '@playwright/test'
import { FakeBackend, fullEvents, sse } from './fixtures.ts'

/** Replaces the browser's speech features, so no microphone or sound is needed. */
async function open(page: Page, speech: 'simulated' | 'none') {
  const backend = new FakeBackend()
  backend.stream = (id) => sse(fullEvents(id))
  await backend.install(page)
  await page.addInitScript((mode) => {
    const w = window as unknown as Record<string, unknown>
    delete w.SpeechRecognition
    delete w.webkitSpeechRecognition
    if (mode === 'none') {
      delete (Window.prototype as unknown as Record<string, unknown>).speechSynthesis
      delete w.speechSynthesis
      return
    }
    w.webkitSpeechRecognition = class {
      onresult: ((e: unknown) => void) | null = null
      onerror: ((e: unknown) => void) | null = null
      onend: (() => void) | null = null
      start() {
        w.hear = (transcript: string) => {
          this.onresult?.({ results: [[{ transcript }]] })
          this.onend?.()
        }
        w.fail = (error: string) => {
          this.onerror?.({ error })
          this.onend?.()
        }
      }
      stop() {
        this.onend?.()
      }
      abort() {}
    }
    const spoken: string[] = []
    let current: SpeechSynthesisUtterance | null = null
    w.spoken = spoken
    Object.defineProperty(window, 'speechSynthesis', {
      value: {
        speak: (u: SpeechSynthesisUtterance) => {
          current = u
          spoken.push(u.text)
        },
        cancel: () => {
          const last = current
          current = null
          last?.onend?.(new Event('end') as SpeechSynthesisEvent)
        },
      },
    })
  }, speech)
  await page.goto('/')
  return backend
}

const call = (page: Page, name: string, value: string) =>
  page.evaluate(([n, v]) => (window as unknown as Record<string, (v: string) => void>)[n](v), [name, value])

test('spoken words are written into the box and wait to be checked', async ({ page }) => {
  const backend = await open(page, 'simulated')
  const box = page.getByLabel('Your question')
  await page.getByRole('button', { name: 'Speak' }).click()
  await expect(page.getByText('Listening. Check the text before you send it.')).toBeVisible()
  await call(page, 'hear', 'compare LA and Santa Ana')
  await expect(box).toHaveValue('compare LA and Santa Ana')
  expect(backend.requests).toHaveLength(0)
  await page.getByRole('button', { name: 'Send' }).click()
  await expect(page.locator('.answer-text')).toBeVisible()
  expect(backend.requests[0].message).toBe('compare LA and Santa Ana')
})

test('a blocked microphone is explained', async ({ page }) => {
  await open(page, 'simulated')
  await page.getByRole('button', { name: 'Speak' }).click()
  await call(page, 'fail', 'not-allowed')
  await expect(page.getByText('The browser did not allow the microphone.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Speak' })).toBeEnabled()
})

test('an answer can be read aloud and stopped', async ({ page }) => {
  await open(page, 'simulated')
  await page.getByLabel('Your question').fill('long haul')
  await page.keyboard.press('Enter')
  await page.getByRole('button', { name: 'Read aloud' }).click()
  const text = await page.locator('.answer-text').textContent()
  expect(await page.evaluate(() => (window as unknown as { spoken: string[] }).spoken)).toEqual([text])
  await page.getByRole('button', { name: 'Stop reading' }).click()
  await expect(page.getByRole('button', { name: 'Read aloud' })).toBeVisible()
})

test('a browser without speech features shows no voice buttons', async ({ page }) => {
  await open(page, 'none')
  await page.getByLabel('Your question').fill('long haul')
  await page.keyboard.press('Enter')
  await expect(page.locator('.answer-text')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Speak' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Read aloud' })).toHaveCount(0)
  await expect(page.getByText('online service')).toHaveCount(0)
})

test('on an insecure address the microphone is explained, not started', async ({ page }) => {
  await page.addInitScript(() => Object.defineProperty(window, 'isSecureContext', { value: false }))
  await open(page, 'simulated')
  await page.getByRole('button', { name: 'Speak' }).click()
  await expect(page.getByText('only on a secure address, one that starts with https')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Speak' })).toBeEnabled()
})
