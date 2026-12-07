import { defineConfig, devices } from '@playwright/test'

const url = process.env.SERVICEPILOT_BROWSER_URL ?? 'http://127.0.0.1:5173'
export default defineConfig({
  testDir: './e2e',
  timeout: 35_000,
  expect: { timeout: 10_000 },
  use: {
    ...devices['Desktop Chrome'],
    baseURL: url,
    channel: process.env.SERVICEPILOT_BROWSER_CHANNEL,
    trace: 'retain-on-failure',
  },
  webServer: process.env.SERVICEPILOT_BROWSER_URL || process.env.SERVICEPILOT_FIXTURE_BUILD === '1' ? undefined : {
    command: 'node node_modules/vite/bin/vite.js',
    url,
    reuseExistingServer: true,
    timeout: 25_000,
  },
})
