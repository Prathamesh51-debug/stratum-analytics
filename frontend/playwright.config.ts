import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './tests',
  timeout: 90_000,
  workers: 1,
  use: {
    baseURL: process.env.EDA_TEST_URL || 'http://127.0.0.1:5173',
    httpCredentials: process.env.EDA_TEST_PASSWORD ? {
      username: process.env.EDA_TEST_USERNAME || 'analyst',
      password: process.env.EDA_TEST_PASSWORD,
    } : undefined,
    viewport: { width: 1440, height: 1000 },
    launchOptions: { executablePath: process.env.EDA_BROWSER_PATH },
  },
})
