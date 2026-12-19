import { expect, test } from '@playwright/test'
import { answer, FakeBackend, forecastResult, run } from './fixtures.ts'

test('a forecast growth rate reads as a percentage per year and is labelled as a forecast', async ({ page }) => {
  const backend = new FakeBackend()
  backend.finish = (runId, request) =>
    run(runId, request.message, {
      answer: answer(runId, { text: 'Demand test answer.', result: forecastResult() }),
    })
  await backend.install(page)
  await page.goto('/')
  await page.getByLabel('Your question').fill('What is the demand at SFO?')
  await page.keyboard.press('Enter')
  await expect(page.locator('.answer-text')).toContainText('Demand test answer.')

  const figure = page.locator('dd').filter({ has: page.locator('.metric-value') })
  await expect(figure.locator('.metric-value')).toHaveText('3.7% per year')
  await expect(figure).toContainText('Forecast')
  await expect(figure).not.toContainText('From reported data')
  await expect(figure).not.toContainText('fraction')
})
