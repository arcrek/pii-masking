import { defineConfig } from '@playwright/test'

const port = 4175

export default defineConfig({
  testDir: './tests',
  testIgnore: '**/api-errors.spec.js',
  use: {
    baseURL: `http://127.0.0.1:${port}`,
    channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
    trace: 'retain-on-failure',
  },
  projects: [
    { name: 'desktop', use: { viewport: { width: 1440, height: 900 } } },
    { name: 'mobile', use: { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true } },
  ],
  webServer: {
    command: `npm run build && npm exec -- vite preview --host 127.0.0.1 --port ${port} --strictPort`,
    url: `http://127.0.0.1:${port}`,
    reuseExistingServer: false,
    env: {
      ...process.env,
      VITE_API_MODE: 'mock',
      VITE_REVIEW_ADAPTER_MODE: 'mock',
    },
  },
})
