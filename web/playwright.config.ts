import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { defineConfig, devices } from '@playwright/test'

// The real backend (`omni-bi serve`) serving the built UI, with a scripted mock LLM and a
// throwaway data directory. Run `npm run build` first, then:
//   npm run e2e          -> project "e2e": behavioural end-to-end test
//   npm run screenshots  -> projects "guide" and "guide-v02": regenerate docs/images/*.png
//   npm run e2e:mobile   -> project "mobile": the v0.2 scenario on a 390px phone, then desktop
// The mock script is consumed by one run, so each command starts its own fresh server.
const port = Number(process.env.E2E_PORT ?? 8766)
const dataDir = mkdtempSync(join(tmpdir(), 'omni-bi-e2e-'))

export default defineConfig({
  testDir: 'e2e',
  timeout: 60_000,
  use: { baseURL: `http://127.0.0.1:${port}`, trace: 'retain-on-failure' },
  projects: [
    { name: 'e2e', testMatch: 'workbench.spec.ts', use: { ...devices['Desktop Chrome'] } },
    {
      name: 'mobile',
      testMatch: 'mobile.spec.ts',
      use: { ...devices['Desktop Chrome'], viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true },
    },
    {
      name: 'guide',
      testMatch: 'guide.shots.ts',
      use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 },
    },
    {
      name: 'guide-v02',
      testMatch: 'guide.shots.ts',
      use: { ...devices['Desktop Chrome'], viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 1 },
    },
  ],
  webServer: {
    command: `uv run omni-bi serve --host 127.0.0.1 --port ${port}`,
    cwd: '..',
    url: `http://127.0.0.1:${port}/healthz`,
    reuseExistingServer: false,
    timeout: 60_000,
    env: {
      OMNI_DATA_DIR: dataDir,
      LLM_PROVIDER: 'mock',
      OMNI_MOCK_SCRIPT: process.env.E2E_MOCK_SCRIPT ?? 'tests/fixtures/mock_script_northeast.json',
      OMNI_MOCK_DELAY_MS: process.env.E2E_MOCK_DELAY_MS ?? '250',
      OMNI_API_KEY: '',
    },
  },
})
