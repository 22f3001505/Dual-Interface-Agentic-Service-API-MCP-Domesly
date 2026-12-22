import { defineConfig } from '@playwright/test'

// Only browser-local sample data and the public integration simulator.
// Never select connected.spec.ts or pass operator credentials to these runs.
export default defineConfig({
  testDir: './e2e',
  workers: 1,
  timeout: 65000,
  expect: { timeout: 20000 },
  use: { baseURL: 'https://domesly.vercel.app', viewport: { width: 1440, height: 940 } },
  projects: [
    { name: 'public-calendar', testMatch: /(?:layout|meeting)\.spec\.ts$/ },
    { name: 'public-workspace', testMatch: /workspace\.spec\.ts$/, grep: /@public/ },
  ],
})
