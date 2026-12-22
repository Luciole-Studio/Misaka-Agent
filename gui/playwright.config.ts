import { defineConfig } from '@playwright/test'
export default defineConfig({
  testDir: 'e2e',
  timeout: 40000,
  retries: 0,
  workers: 1,
  use: {
    locale: 'zh-CN',
    viewport: { width: 1440, height: 900 },
    launchOptions: { executablePath: process.env.CHROMIUM_BIN || undefined },
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
})
