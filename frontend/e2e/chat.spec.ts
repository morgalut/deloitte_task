import { expect, test, type Page } from '@playwright/test'
import { ANCHORAGE, answer, events, FakeBackend, fullEvents, longHaulResult, run, SESSION, sse } from './fixtures.ts'

const question = (page: Page) => page.getByLabel('Your question')

const restoreSession = (page: Page) =>
  page.addInitScript((id) => localStorage.setItem('airport-intelligence.session', id), SESSION)

async function open(page: Page, setup: (b: FakeBackend) => void = () => {}) {
  const backend = new FakeBackend()
  setup(backend)
  await backend.install(page)
  await page.goto('/')
  return backend
}

async function expectNoPageOverflow(page: Page) {
  const { content, viewport } = await page.evaluate(() => ({
    content: document.documentElement.scrollWidth,
    viewport: document.documentElement.clientWidth,
  }))
  expect(content).toBeLessThanOrEqual(viewport)
}

test('an example question leads to an answer, chart, table and source link', async ({ page }) => {
  const backend = await open(page)
  await page.getByRole('button', { name: ANCHORAGE }).click()

  await expect(page.getByRole('heading', { level: 2, name: ANCHORAGE })).toBeVisible()
  await expect(page.locator('.answer-text')).toContainText('12.3% of scheduled passenger departures')
  await expect(page.getByText('January to December 2025')).toBeVisible()
  await expect(page.getByText('1,234 of 10,000')).toBeVisible()
  await expect(page.getByText('not from a language model')).toBeVisible()
  await expect(page.getByText('AI wording unavailable: no Gemini key')).toBeVisible()

  const table = page.getByRole('table', { name: 'Departures by distance band' })
  await expect(table.getByRole('row', { name: /3,000 miles or more/ })).toContainText('12.3%')
  await expect(page.getByRole('img', { name: /Chart: Share of departures/ }).locator('svg')).toBeVisible()

  const link = page.getByRole('link', { name: 'T-100 segment data (test fixture)' })
  await expect(link).toHaveAttribute('href', 'https://www.transtats.bts.gov/')
  await expect(link).toHaveAttribute('rel', 'noreferrer')
  await expect(page.getByText('Version 2025-12, retrieved 1 Dec 2026')).toBeVisible()
  // An address that is not http(s) is never a link.
  await expect(page.getByText('Source with an unsafe address')).toBeVisible()
  await expect(page.getByRole('link', { name: 'Source with an unsafe address' })).toHaveCount(0)

  await expect(page.getByTestId('announcer')).toContainText('Answer ready. In 2025, 12.3%')
  // The model is available, so the question goes to it without a tool request.
  expect(backend.requests).toHaveLength(1)
  expect(backend.requests[0].tool_request).toBeUndefined()
})

const EXAMPLES = [
  [ANCHORAGE, { tool: 'long_haul', args: { airport: 'ANC', year: 2025, threshold_miles: 3000 } }],
  ['Compare LA and Santa Ana', { tool: 'compare', args: { airports: ['LAX', 'SNA'], year: 2025 } }],
  ['Which airports in New England', { tool: 'rank', args: { region: 'New England', year: 2025 } }],
  ['What is the unmet flight demand', { tool: 'demand', args: { airport: 'SFO', year: 2025 } }],
  ['Forecast SFO passengers', { tool: 'forecast', args: { airport: 'SFO', horizon: 12 } }],
  [
    'Which New England airports had',
    {
      tool: 'query',
      args: { subject: 'delays', dimensions: ['airport'], metrics: ['delay_rate'], region: 'New England', year: 2025 },
    },
  ],
] as const

test('every example runs its calculation directly when there is no model', async ({ page }) => {
  const backend = await open(page, (b) => (b.status.model_available = false))
  await expect(page.getByText('The language model is not available.')).toBeVisible()
  await expect(page.locator('.examples button')).toHaveCount(EXAMPLES.length)
  // The list stays below the newest answer, so the examples can be asked one after another.
  for (const [i, [name]] of EXAMPLES.entries()) {
    await page.getByRole('button', { name }).click()
    await expect(page.locator('.answer-text')).toHaveCount(i + 1)
    await expect(page.locator('.examples')).toHaveCount(1)
  }
  expect(backend.requests.map((r) => r.tool_request)).toEqual(EXAMPLES.map(([, request]) => request))

  await question(page).fill(ANCHORAGE)
  await question(page).press('Enter')
  await expect.poll(() => backend.requests.length).toBe(EXAMPLES.length + 1)
  expect(backend.requests.at(-1)?.tool_request).toEqual(EXAMPLES[0][1])
})

test('when the model fails on a question, the examples are offered and skip the model', async ({ page }) => {
  const backend = await open(page, (b) => {
    b.finish = (id, request) =>
      request.tool_request
        ? run(id, request.message)
        : run(id, request.message, {
            state: 'PARTIAL',
            answer: answer(id, { status: 'error', text: 'The AI service is unavailable right now.', result: null }),
          })
  })
  await page.getByRole('button', { name: 'Compare LA and Santa Ana' }).click()
  await expect(page.getByText('The AI service is unavailable right now.').first()).toBeVisible()
  expect(backend.requests[0].tool_request).toBeUndefined()

  await page.getByRole('button', { name: 'Compare LA and Santa Ana' }).click()
  await expect(page.locator('.answer-text')).toHaveCount(2)
  expect(backend.requests[1].tool_request).toEqual(EXAMPLES[1][1])
  await expect(page.locator('.examples')).toHaveCount(0)
})

test('a missing value reads "Not available", never 0', async ({ page }) => {
  await open(page)
  await page.getByRole('button', { name: ANCHORAGE }).click()
  const cells = page.getByRole('row', { name: /Distance not reported/ }).getByRole('cell')
  await expect(cells).toHaveText(['Distance not reported', 'Not available', 'Not available', '2'])
  await expect(page.locator('.metrics > div', { hasText: 'Median distance' })).toContainText('Not available')
  await expect(page.getByText('1 row has a value that is not available and not drawn.')).toBeVisible()
})

test('a new threshold reruns the calculation for the same airport and year', async ({ page }) => {
  const backend = await open(page, (b) => {
    b.finish = (id, request) => {
      const tool = request.tool_request
      const miles = tool?.tool === 'long_haul' ? tool.args.threshold_miles : 3000
      return run(id, request.message, {
        answer: answer(id, { text: `Answer at ${miles} miles.`, result: longHaulResult(miles) }),
      })
    }
  })
  await page.getByRole('button', { name: ANCHORAGE }).click()
  const input = page.getByLabel('Long-haul threshold in miles')
  await expect(input).toHaveValue('3000')

  await input.fill('0')
  await input.press('Enter')
  await expect(page.getByText('Enter a whole number from 1 to 12,000.')).toBeVisible()
  expect(backend.requests).toHaveLength(1)

  await input.fill('4500')
  await page.getByRole('button', { name: 'Recalculate' }).click()
  await expect(page.getByText('Answer at 4500 miles.', { exact: true })).toBeVisible()
  expect(backend.requests).toHaveLength(2)
  expect(backend.requests[1].tool_request).toEqual({
    tool: 'long_haul',
    args: { airport: 'ANC', year: 2025, threshold_miles: 4500 },
  })
  expect(backend.sessionsCreated).toBe(1)
})

test('when the backend is down, the text is kept and can be sent again', async ({ page }) => {
  const backend = await open(page, (b) => (b.down = true))
  await expect(page.getByText('The server could not be reached.')).toBeVisible()

  await question(page).fill('How busy is Boston?')
  await question(page).press('Enter')
  await expect(page.getByText('This question was not sent: “How busy is Boston?”')).toBeVisible()
  await expect(question(page)).toHaveValue('How busy is Boston?')

  backend.down = false
  await page.getByRole('button', { name: 'Try again' }).click()
  await expect(page.getByRole('heading', { name: 'How busy is Boston?' })).toBeVisible()
  await expect(page.locator('.answer-text')).toBeVisible()
  await expect(question(page)).toHaveValue('')
  expect(backend.requests.map((r) => r.message)).toEqual(['How busy is Boston?'])
})

test('a failed run says so and can be asked again', async ({ page }) => {
  let fail = true
  const backend = await open(page, (b) => {
    b.stream = (id) => sse(events(id, [['request.started', null], ['tool.started', null], ['tool.failed', 20], ['request.failed', 25]]))
    b.finish = (id, request) =>
      fail ? run(id, request.message, { state: 'FAILED', answer: null }) : run(id, request.message)
  })
  await question(page).fill('Will this fail?')
  await page.getByRole('button', { name: 'Send' }).click()
  await expect(page.getByText('The question could not be answered because the run failed.')).toBeVisible()

  await page.getByText('Steps taken').click()
  await expect(page.getByText('Calculation, failed')).toBeVisible()

  fail = false
  await page.getByRole('button', { name: 'Ask again' }).click()
  await expect(page.locator('.answer-text')).toBeVisible()
  expect(backend.requests.map((r) => r.message)).toEqual(['Will this fail?', 'Will this fail?'])
})

test('a reload restores the conversation', async ({ page }) => {
  const backend = await open(page)
  await page.getByRole('button', { name: ANCHORAGE }).click()
  await expect(page.locator('.answer-text')).toBeVisible()

  await page.reload()
  await expect(page.getByRole('heading', { level: 2, name: ANCHORAGE })).toBeVisible()
  await expect(page.locator('.answer-text')).toContainText('12.3%')

  // A follow-up stays in the same session.
  await question(page).fill('And in 2024?')
  await question(page).press('Enter')
  await expect(page.locator('.answer-text')).toHaveCount(2)
  expect(backend.sessionsCreated).toBe(1)
})

test('a session the server no longer knows is replaced', async ({ page }) => {
  await restoreSession(page)
  const backend = await open(page, (b) => (b.sessionLost = true))
  await expect(page.getByText('a new one was started')).toBeVisible()
  await page.getByRole('button', { name: ANCHORAGE }).click()
  await expect(page.locator('.answer-text')).toBeVisible()
  expect(backend.sessionsCreated).toBe(1)
})

test('progress survives a dropped stream without repeating steps', async ({ page }) => {
  let finished = false
  const backend = await open(page, (b) => {
    b.isFinished = () => finished
    // Connections replay everything so far; the run ends once `finished` is set.
    b.stream = (id) => sse(finished ? fullEvents(id) : fullEvents(id).slice(0, 6))
  })
  await page.getByRole('button', { name: ANCHORAGE }).click()
  await page.getByText('Steps taken').click()
  await expect(page.locator('.steps li')).toHaveCount(5)
  await expect.poll(() => backend.streamCalls).toBeGreaterThan(2)
  await expect(page.locator('.steps li')).toHaveCount(5)
  await expect(page.locator('.progress')).toHaveText(/Calculating|Reconnecting/)

  finished = true
  await expect(page.locator('.answer-text')).toBeVisible()
  await expect(page.locator('.steps li')).toHaveCount(6)
  await expect(page.locator('.steps')).toContainText('1,204 tokens in, 88 tokens out')
  await expect(page.locator('.steps')).toContainText('640 ms')
})

test('no data, partial answers and clarifications are stated plainly', async ({ page }) => {
  await restoreSession(page)
  await open(page, (b) => {
    b.status.snapshot_id = null
    b.runs = [
      run('a', 'Partial question', { state: 'PARTIAL', answer: answer('a', { status: 'partial' }) }),
      run('b', 'Vague question', {
        answer: answer('b', { status: 'clarification', text: 'Which airport do you mean?', result: null }),
      }),
    ]
  })
  await expect(page.getByText('No flight data is loaded.')).toBeVisible()
  await expect(page.getByText('This answer is partial')).toBeVisible()
  await expect(page.getByText('Which airport do you mean?')).toBeVisible()
  await expect(page.getByText('Reply below to continue.')).toBeVisible()
})

test('the keyboard is enough to write, send and reach the table', async ({ page }) => {
  const backend = await open(page)
  await question(page).focus()
  await page.keyboard.type('Line one')
  await page.keyboard.press('Shift+Enter')
  await page.keyboard.type('line two')
  await page.keyboard.press('Enter')
  await expect(page.locator('.answer-text')).toBeVisible()
  expect(backend.requests[0].message).toBe('Line one\nline two')
  const region = page.getByRole('region', { name: 'Departures by distance band' })
  await region.focus()
  await expect(region).toBeFocused()
})

for (const colorScheme of ['light', 'dark'] as const) {
  for (const width of [1280, 360]) {
    test(`no page overflow at ${width} px, ${colorScheme}`, async ({ page }) => {
      await page.emulateMedia({ colorScheme })
      await page.setViewportSize({ width, height: 800 })
      await open(page)
      await expectNoPageOverflow(page)
      const shots = process.env.SCREENSHOT_DIR
      if (shots) await page.screenshot({ path: `${shots}/empty-${width}-${colorScheme}.png` })

      await page.getByRole('button', { name: ANCHORAGE }).click()
      await expect(page.locator('.chart svg')).toBeVisible()
      await expectNoPageOverflow(page)
      if (width === 360) {
        // The wide table scrolls inside its own box.
        const inner = await page.locator('.table-scroll').evaluate((el) => el.scrollWidth > el.clientWidth)
        expect(inner).toBe(true)
      }
      if (shots) {
        await page.screenshot({ path: `${shots}/viewport-${width}-${colorScheme}.png` })
        await page.screenshot({
          path: `${shots}/answer-${width}-${colorScheme}.png`,
          fullPage: true,
          // Otherwise the fixed question box covers part of the long picture.
          style: '.composer { position: static }',
        })
      }
    })
  }
}

test('the loaded data is listed, and a state with a gap has its own row', async ({ page }) => {
  const year = (state: string, y: number, rows: number) => ({
    key: `${state}-${y}`, rows, first: `${y}-01-01`, last: `${y}-12-01`, scope: '',
  })
  await page.setViewportSize({ width: 360, height: 800 })
  const backend = await open(page, (b) => {
    b.status.coverage = {
      gaps: [],
      sources: {
        BTS_T100: {
          rows: 1600,
          rejected: 3,
          partitions: [year('AK', 2024, 100), year('AK', 2025, 200), year('CA', 2024, 300), year('CA', 2025, 400), year('VT', 2025, 600)],
        },
        FAA_TAF: { rows: 50, rejected: 0, partitions: [{ key: '2025', rows: 50, first: null, last: null, scope: 'AK+CA' }] },
      },
    }
  })
  const table = page.getByRole('table', { name: 'Which data is loaded' })
  await expect(table).toBeHidden()
  await page.getByText('Which data is loaded').click()
  const cells = (name: RegExp) => table.getByRole('row', { name }).getByRole('cell')
  const t100 = 'BTS T-100: traffic by route'
  await expect(cells(/AK, CA Jan 2024/)).toHaveText([t100, 'AK, CA', 'Jan 2024 to Dec 2025', '1,000'])
  await expect(cells(/VT/)).toHaveText([t100, 'VT', 'Jan 2025 to Dec 2025', '600'])
  await expect(cells(/FAA/)).toHaveText(['FAA airport forecast', 'AK, CA', '2025 edition', '50'])
  await expect(page.getByText('3 rows failed the loading checks')).toBeVisible()
  await expectNoPageOverflow(page)

  // On a wide screen the whole table fits, with every loaded state in one row.
  const states = ['AK', 'CA', 'CT', 'MA', 'ME', 'NH', 'RI', 'VT']
  backend.status.coverage!.sources!.BTS_T100.partitions = states.flatMap((s) => [year(s, 2024, 99999), year(s, 2025, 99999)])
  await page.setViewportSize({ width: 1000, height: 800 })
  await page.reload()
  await page.getByText('Which data is loaded').click()
  await expect(cells(/T-100/)).toContainText([t100, states.join(', ')])
  expect(await page.locator('.coverage .table-scroll').evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true)
})

test('a new session clears the page, forgets the old one and starts with the next question', async ({ page }) => {
  const backend = await open(page)
  const button = page.getByRole('button', { name: 'New session' })
  await expect(button).toHaveCount(0) // nothing to leave yet

  await question(page).fill('First question')
  await page.keyboard.press('Enter')
  await expect(page.getByRole('heading', { name: 'First question' })).toBeVisible()
  await question(page).fill('Not sent yet')
  await button.click()

  await expect(page.getByRole('heading', { name: 'First question' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: ANCHORAGE })).toBeVisible()
  await expect(question(page)).toBeFocused()
  await expect(question(page)).toHaveValue('Not sent yet')
  await expect(button).toHaveCount(0)
  expect(backend.sessionsCreated).toBe(1) // no empty session is made on the server

  await page.reload()
  await expect(page.getByRole('button', { name: ANCHORAGE })).toBeVisible()
  await question(page).fill('Second question')
  await page.keyboard.press('Enter')
  await expect(page.getByRole('heading', { name: 'Second question' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'First question' })).toHaveCount(0)
  expect(backend.sessionsCreated).toBe(2)
})
