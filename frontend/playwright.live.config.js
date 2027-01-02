import os from 'node:os'
import path from 'node:path'
import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './tests-live',
  outputDir: process.env.QA02_OUTPUT_DIR || path.join(os.tmpdir(), 'pii-qa02-results'),
  workers: 1,
  retries: 0,
  timeout: Number(process.env.QA02_TEST_TIMEOUT_MS || 300_000),
  expect: {
    timeout: 15_000,
  },
  use: {
    baseURL: process.env.QA02_BASE_URL || 'http://127.0.0.1:8000',
    channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
    trace: process.env.QA02_TRACE === '1' ? 'retain-on-failure' : 'off',
  },
  projects: [
    {
      name: 'desktop',
      use: {
        viewport: { width: 1440, height: 900 },
      },
    },
  ],
})
