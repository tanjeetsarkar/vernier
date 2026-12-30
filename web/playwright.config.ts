import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { defineConfig, devices } from '@playwright/test'

// The real backend serving the built UI with fixture-only public acquisition, a scripted
// mock LLM and a throwaway data directory. Run `npm run build` first, then:
//   npm run e2e          -> project "e2e": behavioural end-to-end test
//   npm run screenshots  -> projects "guide" and "guide-v02": regenerate docs/images/*.png
//   npm run e2e:mobile   -> project "mobile": the v0.2 scenario on a 390px phone, then desktop
//   npm run e2e:board    -> projects "board" and "board-mobile": v0.3 investigation
// The mock script is consumed by one run, so each command starts its own fresh server.
const port = Number(process.env.E2E_PORT ?? 8766)
const externalBaseUrl = process.env.E2E_BASE_URL?.trim() || ''
const dataDir = mkdtempSync(join(tmpdir(), 'omni-bi-e2e-'))

export default defineConfig({
  testDir: 'e2e',
  timeout: 60_000,
  use: { baseURL: externalBaseUrl || `http://127.0.0.1:${port}`, trace: 'retain-on-failure' },
  projects: [
    { name: 'e2e', testMatch: ['workbench.spec.ts', 'projects.spec.ts'], use: { ...devices['Desktop Chrome'] } },
    {
      name: 'mobile',
      testMatch: ['mobile.spec.ts', 'projects.spec.ts'],
      use: { ...devices['Desktop Chrome'], viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true },
    },
    {
      name: 'board',
      testMatch: 'investigation_board.spec.ts',
      use: { ...devices['Desktop Chrome'], viewport: { width: 1280, height: 800 } },
    },
    {
      name: 'board-mobile',
      testMatch: 'investigation_board.spec.ts',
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
    {
      name: 'guide-v03',
      testMatch: 'guide.shots.ts',
      use: { ...devices['Desktop Chrome'], viewport: { width: 1280, height: 800 }, deviceScaleFactor: 1 },
    },
  ],
  ...(externalBaseUrl
    ? {}
    : {
        webServer: {
          command: 'uv run python -m tests.e2e_browser_server',
          cwd: '..',
          url: `http://127.0.0.1:${port}/healthz`,
          reuseExistingServer: false,
          timeout: 60_000,
          env: {
            OMNI_DATA_DIR: dataDir,
            OMNI_HOST: '127.0.0.1',
            OMNI_PORT: String(port),
            OMNI_CONTACT_USER_AGENT: 'Vernier Browser Fixture (fixtures@example.invalid)',
            LLM_PROVIDER: 'mock',
            OMNI_AUTO_DIGEST_LLM: 'false',
            OMNI_MOCK_SCRIPT: process.env.E2E_MOCK_SCRIPT ?? 'tests/fixtures/mock_script_northeast.json',
            OMNI_MOCK_DELAY_MS: process.env.E2E_MOCK_DELAY_MS ?? '250',
            OMNI_API_KEY: '',
          },
        },
      }),
})
