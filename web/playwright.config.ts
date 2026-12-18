import { defineConfig } from '@playwright/test'

const webHost = process.env.CARDS_E2E_WEB_HOST || '127.0.0.1'
const webPort = process.env.CARDS_E2E_WEB_PORT || '5180'

export default defineConfig({
  testDir: './e2e',
  timeout: 30_000,
  expect: { timeout: 7_000 },
  fullyParallel: false,
  workers: 1,
  reporter: 'list',
  use: {
    baseURL: `http://${webHost}:${webPort}`,
    // Use an installed system Chrome/Edge channel unless overridden. Browser
    // binaries are not downloaded by default for this isolated test suite.
    channel: process.env.PLAYWRIGHT_CHANNEL || 'chrome',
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
