import { defineConfig } from '@playwright/test'

const webUrl =
  process.env.CARDS_SMOKE_WEB_URL || 'http://127.0.0.1:5192'
// Locally use an installed Chrome/Edge channel unless overridden, matching the
// mock-browser and real-API smoke suites. CI can leave PLAYWRIGHT_CHANNEL unset
// for bundled Chromium.
const channel =
  process.env.PLAYWRIGHT_CHANNEL || (process.env.CI ? undefined : 'chrome')

export default defineConfig({
  testDir: './integration',
  testMatch: '**/production-build.spec.ts',
  outputDir:
    process.env.CARDS_SMOKE_ARTIFACT_DIR ||
    'test-results/production-build',
  timeout: 45_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  workers: 1,
  reporter: 'list',
  use: {
    baseURL: webUrl,
    channel,
    trace: 'retain-on-failure',
  },
})
