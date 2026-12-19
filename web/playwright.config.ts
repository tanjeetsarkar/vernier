import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { defineConfig, devices } from '@playwright/test'

// End-to-end: the real backend (`omni-bi serve`) serving the built UI, with a scripted mock
// LLM and a throwaway data directory. Run `npm run build` first, then `npm run e2e`.
const port = Number(process.env.E2E_PORT ?? 8766)
const dataDir = mkdtempSync(join(tmpdir(), 'omni-bi-e2e-'))

export default defineConfig({
  testDir: 'e2e',
  timeout: 60_000,
  use: { baseURL: `http://127.0.0.1:${port}`, trace: 'retain-on-failure' },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: {
    command: `uv run omni-bi serve --host 127.0.0.1 --port ${port}`,
    cwd: '..',
    url: `http://127.0.0.1:${port}/healthz`,
    reuseExistingServer: false,
    timeout: 60_000,
    env: {
      OMNI_DATA_DIR: dataDir,
      LLM_PROVIDER: 'mock',
      OMNI_MOCK_SCRIPT: 'tests/fixtures/mock_script_northeast.json',
      OMNI_MOCK_DELAY_MS: '250',
      OMNI_API_KEY: '',
    },
  },
})
