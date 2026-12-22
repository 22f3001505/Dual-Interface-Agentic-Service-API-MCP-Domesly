import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './e2e',
  workers: 1,
  use: { baseURL: 'http://127.0.0.1:5192', viewport: { width: 1440, height: 940 } },
  webServer: {
    command: 'npm run dev -- --port 5192 --strictPort',
    url: 'http://127.0.0.1:5192/app/',
    reuseExistingServer: !process.env.CI && process.env.DOMESLY_BROWSER_INTEGRATION !== '1',
  },
})
