import { defineConfig } from '@playwright/test'

const webHost = process.env.CARDS_E2E_WEB_HOST || '127.0.0.1'
const webPort = process.env.CARDS_E2E_WEB_PORT || '5180'
// Locally use an installed Chrome/Edge channel unless overridden. In CI, use
// Playwright's bundled Chromium installed by `playwright install chromium`.
const channel = process.env.PLAYWRIGHT_CHANNEL || (process.env.CI ? undefined : 'chrome')

export default defineConfig({
  testDir: './e2e',
  timeout: 30_000,
  expect: { timeout: 7_000 },
  fullyParallel: false,
  workers: 1,
  reporter: 'list',
  use: {
    baseURL: `http://${webHost}:${webPort}`,
    // Local runs default to an installed Chrome channel; CI uses bundled
    // Chromium unless PLAYWRIGHT_CHANNEL explicitly selects another channel.
    channel,
    trace: 'retain-on-failure',
  },
  webServer: [
    {
      command: 'node scripts/e2e/mock-api.mjs',
      url: 'http://127.0.0.1:5181/health',
      reuseExistingServer: false,
      timeout: 15_000,
      env: {
        CARDS_E2E_MOCK_HOST: '127.0.0.1',
        CARDS_E2E_MOCK_PORT: '5181',
      },
    },
    {
      command: 'node scripts/e2e/vite-server.mjs',
      url: `http://${webHost}:${webPort}`,
      reuseExistingServer: false,
      timeout: 30_000,
      env: {
        CARDS_E2E_WEB_HOST: webHost,
        CARDS_E2E_WEB_PORT: String(webPort),
        CARDS_E2E_MOCK_HOST: '127.0.0.1',
        CARDS_E2E_MOCK_PORT: '5181',
      },
    },
  ],
})
