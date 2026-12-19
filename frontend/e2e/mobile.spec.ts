import { devices, expect, test } from '@playwright/test'
import { ANCHORAGE, answer, FakeBackend, rankResult, run } from './fixtures.ts'

// A phone screen with touch. The browser stays the one from the configuration.
const { viewport, userAgent, deviceScaleFactor, isMobile, hasTouch } = devices['Pixel 7']
test.use({ viewport, userAgent, deviceScaleFactor, isMobile, hasTouch })

test('a conversation works by touch on a phone', async ({ page }) => {
  const backend = new FakeBackend()
  backend.finish = (id, request) => {
    const result = rankResult()
    result.scope.parameters = {
      region: 'New England', fee_usd: 4.5, years: 20, interest_percent: 5, growth_percent: 100,
    }
    return run(id, request.message, { answer: answer(id, { text: 'Bangor ranks first in this test.', result }) })
  }
  await backend.install(page)
  await page.goto('/')
  await page.getByRole('button', { name: ANCHORAGE }).tap()
  await expect(page.locator('.answer-text')).toContainText('Bangor ranks first')

  const controls = page.locator('button:visible, input:visible, textarea:visible, summary:visible')
  for (const control of await controls.all()) {
    const box = await control.boundingBox()
    expect(box!.height, await control.innerText()).toBeGreaterThanOrEqual(44)
  }
  for (const field of await page.locator('input, textarea').all()) {
    expect(await field.evaluate((e) => parseFloat(getComputedStyle(e).fontSize))).toBeGreaterThanOrEqual(16)
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)

  await page.getByRole('button', { name: 'New session' }).tap()
  await expect(page.getByRole('button', { name: ANCHORAGE })).toBeVisible()
})

test('the page can be installed as an app', async ({ page, request }) => {
  await new FakeBackend().install(page)
  await page.goto('/')
  const href = await page.locator('link[rel=manifest]').getAttribute('href')
  const manifest = await (await request.get(href!)).json()
  expect(manifest).toMatchObject({ display: 'standalone', start_url: '/', short_name: 'Airports' })
  for (const icon of [...manifest.icons.map((i: { src: string }) => i.src), '/apple-touch-icon.png']) {
    const image = await request.get(icon)
    expect(image.headers()['content-type'], icon).toBe('image/png')
  }
  // The browser's own check of what stops an installation. Tests always run in a private window.
  const devtools = await page.context().newCDPSession(page)
  const { installabilityErrors } = await devtools.send('Page.getInstallabilityErrors')
  expect(installabilityErrors.map((e) => e.errorId).filter((id) => id !== 'in-incognito')).toEqual([])
})
