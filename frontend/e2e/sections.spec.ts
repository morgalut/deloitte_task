import { expect, test, type Page } from '@playwright/test'
import { answer, FakeBackend, RANK_QUESTION, rankResult, run } from './fixtures.ts'

const sectionTitled = (page: Page, name: string) =>
  page.locator('section').filter({ has: page.getByRole('heading', { level: 3, name, exact: true }) })

async function askRanking(page: Page) {
  const backend = new FakeBackend()
  backend.finish = (runId, request) =>
    run(runId, request.message, {
      answer: answer(runId, { text: 'Bangor ranks first in this test.', result: rankResult() }),
    })
  await backend.install(page)
  await page.goto('/')
  await page.getByLabel('Your question').fill(RANK_QUESTION)
  await page.keyboard.press('Enter')
  await expect(page.locator('.answer-text')).toContainText('Bangor ranks first')
}

test('sections below the main table show their heading, note and formatted table', async ({ page }) => {
  await askRanking(page)

  // The main table is still there and comes first.
  await expect(page.getByRole('table', { name: 'Four-indicator ranking' })).toBeVisible()

  const twoIndicator = sectionTitled(page, 'Two-indicator ranking of every eligible airport')
  await expect(
    twoIndicator.getByRole('heading', { level: 3, name: 'Two-indicator ranking of every eligible airport' }),
  ).toBeVisible()
  await expect(twoIndicator.getByText('its scores cannot be compared with the table above')).toBeVisible()
  const table = page.getByRole('table', { name: 'Two-indicator ranking of every eligible airport' })
  await expect(table.getByRole('columnheader', { name: 'Passenger growth', exact: true })).toBeVisible()
  // Same formatting as the main table: percent, thousands separators, decimals, missing values.
  await expect(table.getByRole('row', { name: /ACK/ })).toContainText('8.1%')
  await expect(table.getByRole('row', { name: /ACK/ })).toContainText('146,247')
  await expect(table.getByRole('row', { name: /BGR/ })).toContainText('12.5')
  await expect(table.getByRole('row', { name: /BGR/ })).toContainText('Not available')

  // A section without a note shows just its table.
  await expect(page.getByRole('table', { name: 'Legal and operating limits' })).toContainText('Daily departures cap')

  // A section without rows shows its note only: no table, no "no rows" line.
  const feasibility = sectionTitled(page, 'Expansion feasibility')
  await expect(feasibility.getByText('Insufficient data for every airport')).toBeVisible()
  await expect(feasibility.getByRole('table')).toHaveCount(0)
  await expect(feasibility.getByText('No rows matched')).toHaveCount(0)

  // A section with neither rows nor a note is left out.
  await expect(page.getByRole('heading', { name: 'A section with nothing to show' })).toHaveCount(0)

  // Headings keep the page outline: every table title sits under the question's h2.
  const titles = await page.getByRole('heading', { level: 3 }).allTextContents()
  expect(titles.indexOf('Four-indicator ranking')).toBeLessThan(
    titles.indexOf('Two-indicator ranking of every eligible airport'),
  )
})

test('a section table can be reached and scrolled with the keyboard', async ({ page }) => {
  await askRanking(page)
  const region = page.getByRole('region', { name: 'Legal and operating limits' })
  await region.focus()
  await expect(region).toBeFocused()
})

for (const colorScheme of ['light', 'dark'] as const) {
  test(`sections cause no page overflow at 360 px, ${colorScheme}`, async ({ page }) => {
    await page.emulateMedia({ colorScheme })
    await page.setViewportSize({ width: 360, height: 800 })
    await askRanking(page)
    await expect(page.getByRole('table', { name: 'Legal and operating limits' })).toBeVisible()
    const { content, viewport } = await page.evaluate(() => ({
      content: document.documentElement.scrollWidth,
      viewport: document.documentElement.clientWidth,
    }))
    expect(content).toBeLessThanOrEqual(viewport)
    // Long quoted text wraps onto several lines instead of one very long line.
    const quote = page.getByRole('cell', { name: /deliberately long quotation/ })
    const height = await quote.evaluate((el) => el.getBoundingClientRect().height)
    expect(height).toBeGreaterThan(40)
    const shots = process.env.SCREENSHOT_DIR
    if (shots) {
      await page.screenshot({
        path: `${shots}/sections-360-${colorScheme}.png`,
        fullPage: true,
        style: '.composer { position: static }',
      })
    }
  })
}

test('other fee assumptions rerun the ranking for the same region and year', async ({ page }) => {
  const backend = new FakeBackend()
  backend.finish = (runId, request) => {
    const tool = request.tool_request
    const chosen = (tool?.tool === 'rank' && tool.args.investment) || {
      fee_usd: 4.5, years: 20, interest_percent: 5, growth_percent: 100,
    }
    const result = rankResult()
    result.scope.parameters = { region: 'California', ...chosen }
    return run(runId, request.message, { answer: answer(runId, { text: `Fee ${chosen.fee_usd}.`, result }) })
  }
  await backend.install(page)
  await page.setViewportSize({ width: 360, height: 800 })
  await page.goto('/')
  await page.getByLabel('Your question').fill(RANK_QUESTION)
  await page.keyboard.press('Enter')

  const form = page.getByRole('form', { name: 'Project size assumptions' })
  const fee = form.getByLabel('Fee per passenger, US$')
  await expect(fee).toHaveValue('4.5')
  await form.getByRole('button', { name: 'Recalculate' }).click()
  await expect(form.getByRole('alert')).toHaveText('This answer already uses these values.')
  await fee.fill('9')
  await fee.press('Enter')
  await expect(form.getByRole('alert')).toHaveText('Fee per passenger, US$: enter a number from 0.01 to 4.5.')
  await expect(fee).toHaveAttribute('aria-invalid', 'true')
  await fee.fill('3')
  await form.getByLabel('Years to repay').fill('12.5')
  await fee.press('Enter')
  await expect(form.getByRole('alert')).toContainText('enter a whole number from 5 to 30')
  expect(backend.requests).toHaveLength(1)

  await form.getByLabel('Years to repay').fill('15')
  await form.getByRole('button', { name: 'Recalculate' }).click()
  await expect(page.locator('.answer-text').last()).toHaveText('Fee 3.')
  expect(backend.requests[1].tool_request).toEqual({
    tool: 'rank',
    args: {
      region: 'California',
      year: 2025,
      investment: { fee_usd: 3, years: 15, interest_percent: 5, growth_percent: 100 },
    },
  })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
})

test('a ranking saved before the fee calculation has no assumptions form', async ({ page }) => {
  await askRanking(page)
  await expect(page.getByRole('form', { name: 'Project size assumptions' })).toHaveCount(0)
})
