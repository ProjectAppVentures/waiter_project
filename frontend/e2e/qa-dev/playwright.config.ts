import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: '.',
  testMatch: /(?:sesion|acceso|cualificacion|retoma|admision|producto)\.check\.ts$/,
  timeout: 600_000,
  workers: 1,
  retries: 0,
  reporter: process.env.WAITER_QA_DEV_REPORT
    ? [['list'], ['json', { outputFile: process.env.WAITER_QA_DEV_REPORT }]]
    : 'list',
  use: {
    locale: 'es-CO',
    timezoneId: 'America/Bogota',
    viewport: { width: 1440, height: 900 },
    trace: 'off',
    screenshot: 'off',
    video: 'off',
  },
})
