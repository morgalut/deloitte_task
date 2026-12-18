import { defineConfig, devices } from '@playwright/test'

const url = 'http://127.0.0.1:5179'

export default defineConfig({
  testDir: './e2e',
  // Keep run output out of the source tree.
  outputDir: './node_modules/.tmp/playwright',
  fullyParallel: true,
  reporter: 'list',
  use: {
    ...devices['Desktop Chrome'],
    baseURL: url,
    // Set CHROMIUM_PATH to use a browser other than the build this Playwright version downloads.
    launchOptions: { executablePath: process.env.CHROMIUM_PATH || undefined },
  },
  webServer: {
    command: 'npx vite --host 127.0.0.1 --port 5179 --strictPort',
    url,
    // Every /api call is answered by a fixture. A port nobody listens on makes a missed one fail loudly.
    env: { API_TARGET: 'http://127.0.0.1:9' },
    reuseExistingServer: false,
  },
})
