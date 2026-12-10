import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: '.',
  testMatch: /(?:sesion|acceso)\.check\.ts$/,
  timeout: 600_000,
  workers: 1,
  retries: 0,
  reporter: 'list',
  use: {
    locale: 'es-CO',
    timezoneId: 'America/Bogota',
    viewport: { width: 1440, height: 900 },
    trace: 'off',
    screenshot: 'off',
    video: 'off',
  },
})
