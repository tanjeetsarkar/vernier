import { fileURLToPath } from 'node:url'

import { expect, test } from '@playwright/test'

const fixture = (name: string) => fileURLToPath(new URL(`../../tests/fixtures/${name}`, import.meta.url))
const QUESTION =
  'Why did Q3 revenue dip in the Northeast region, visualize the monthly trend, and recommend whether to shift supplier allocation?'

test('upload data, watch a live investigation, approve the export', async ({ page }) => {
  await page.goto('/')

  // Strictly 3 top-level navigation destinations
  await expect(page.getByTestId('primary-nav').getByRole('button')).toHaveCount(3)

  // 1. Bring data in through AskSurface inline omnibox (no redirect to Data).
  await page.getByTestId('ask-upload-input').setInputFiles(fixture('sample_sales.csv'))
  await expect(page.getByTestId('ask-ingest-pill')).toContainText('Validated')
  await page.getByTestId('ask-upload-input').setInputFiles(fixture('sample_news.xml'))
  await expect(page.getByTestId('ask-ingest-pill')).toContainText('Indexed')

  // AskSurface shows digest and at most 3 starter insight chips.
  await expect(page.getByTestId('digest-card')).toContainText('sample_sales: 96 rows')
  await expect(page.getByTestId('digest-card').getByTestId('kpi-item')).toHaveCount(4)
  await expect(page.getByTestId('starter-chip')).toHaveCount(3)

  // Check DataHub reflects uploaded sources.
  await page.getByTestId('nav-tab-data').click()
  await expect(page.getByTestId('dataset-list')).toContainText('sample_sales')
  await page.getByTestId('nav-tab-workspace').click()

  // 2. Ask; transitions seamlessly into WorkspaceSplit (AnalysisRail + InsightStage).
  await page.getByTestId('prompt-input').fill(QUESTION)
  await page.getByRole('button', { name: 'Ask' }).click()
  await expect(page.getByTestId('workspace-split')).toBeVisible()
  const run = page.getByTestId('run-card').first()
  await expect(run.getByTestId('now-doing')).toBeVisible()
  await expect(run.getByTestId('run-status')).toHaveText('running')

  // 3. The routing step explains where the app decided to look, and why.
  const plan = run.getByTestId('source-plan')
  await expect(plan).toContainText('sample_sales')
  await expect(plan).toContainText('quantitative')

  // 4. Live tool steps stream in, auto-scroll stays pinned at bottom, chart renders, and export waits for approval.
  await expect(run.locator('[data-testid="timeline-step"][data-kind="tool"]')).toHaveCount(5, { timeout: 30_000 })
  const railScroll = page.getByTestId('analysis-rail-scroll')
  await expect.poll(async () => railScroll.evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight)).toBeLessThanOrEqual(48)
  await expect(page.getByTestId('rail-jump-bottom')).toHaveCount(0)
  await expect(page.locator('[data-testid="insight-stage"] [data-testid="view-card"][data-kind="chart"] canvas')).toBeVisible()
  const approval = run.getByTestId('approval-card')
  await expect(approval).toContainText('Exporting the decision brief')
  await expect(run.getByTestId('run-status')).toHaveText('awaiting approval')
  await expect(page.getByTestId('nav-tab-badge-actions')).toHaveText('1')

  await approval.getByRole('button', { name: 'Approve' }).click()
  await expect(run.getByTestId('run-status')).toHaveText('completed', { timeout: 30_000 })
  await expect(approval).toContainText('approved')
  await expect(run.locator('[data-testid="timeline-step"][data-kind="action"]').last()).toContainText('Exported dec_')
  await expect(page.getByTestId('nav-tab-badge-actions')).toHaveCount(0)

  // Scrolling up with the mouse wheel unpins auto-scroll and shows the floating Latest pill; clicking re-pins.
  await railScroll.hover()
  await page.mouse.wheel(0, -600)
  await expect(page.getByTestId('rail-jump-bottom')).toBeVisible()
  await page.getByTestId('rail-jump-bottom').click()
  await expect.poll(async () => railScroll.evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight)).toBeLessThanOrEqual(48)
  await expect(page.getByTestId('rail-jump-bottom')).toHaveCount(0)

  // 5. Stage mode toggle switches between Report (default), Ontology, and Data.
  await page.getByTestId('stage-mode-ontology').click()
  await expect(page.getByTestId('ontology-canvas')).toBeVisible()
  await page.getByTestId('stage-mode-data').click()
  await expect(page.getByTestId('stage-data-table')).toBeVisible()
  await page.getByTestId('stage-mode-report').click()
  await expect(page.getByTestId('report-canvas')).toBeVisible()

  // Extensions plug icon opens the 4-section ExtensionsCatalog slide-over (still 3 primary nav tabs).
  await page.getByTestId('extensions-open').click()
  await expect(page.getByTestId('extensions-catalog')).toBeVisible()
  await expect(page.getByTestId('extensions-section-packs')).toBeVisible()
  await page.getByTestId('sheet-close').click()

  // 6. The answer cites real sources; TrustDrawer opens as a slide-over.
  const answer = run.getByTestId('final-answer')
  await expect(answer.getByTestId('citation')).toHaveCount(2)
  await expect(answer).toContainText('sample_sales')
  await expect(answer.getByTestId('freshness-strip')).toContainText('sample_sales')
  await answer.getByTestId('trust-toggle').click()
  const sheet = page.getByTestId('bottom-sheet')
  await expect(sheet.getByTestId('trust-sql').first()).toContainText('SELECT')
  await page.getByTestId('sheet-close').click()
  await expect(page.locator('[data-testid="view-card"][data-kind="chart"]').getByTestId('freshness-strip')).toBeVisible()
  await answer.getByTestId('citation').first().click()
  await expect(page.getByTestId('citation-popover')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('citation-popover')).toHaveCount(0)

  // 7. Actions hub holds decisions and linked evidence.
  await page.getByTestId('nav-tab-actions').click()
  await page.getByText('Diversify Northeast logistics away from Acme').click()
  await expect(page.getByTestId('decision-evidence')).toContainText('dataset')
  await expect(page.getByTestId('decision-evidence')).toContainText('document')

  // 8. Endorse the run's SQL; it lands in Data -> Metrics & Rules.
  await page.getByTestId('nav-tab-workspace').click()
  await run.getByTestId('endorse-query').click()
  await expect(run.getByTestId('endorse-message')).toContainText('Saved as trusted metric')
  await page.getByTestId('nav-tab-data').click()
  await page.getByTestId('data-tab-metrics').click()
  await expect(page.getByTestId('semantic-list')).toContainText('Endorsed query')
})

test('define, endorse, and remove a metric in Data -> Metrics & Rules', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-tab-data').click()
  await page.getByTestId('data-tab-metrics').click()
  await page.getByTestId('semantic-panel').getByRole('button', { name: '+ New' }).click()
  const form = page.getByTestId('semantic-form')
  await form.getByLabel('Name (e.g. net_revenue)').fill('net_revenue_e2e')
  await form.getByLabel('What it means').fill('Gross revenue minus refunds.')
  await form.getByLabel('Synonyms, comma-separated').fill('net sales, takings')
  await form.getByRole('button', { name: 'Save' }).click()

  const entry = page.getByTestId('semantic-entry').filter({ hasText: 'net_revenue_e2e' })
  await expect(entry).toContainText('Gross revenue minus refunds.')
  const toggle = entry.getByLabel('Endorse net_revenue_e2e')
  await expect(toggle).toBeChecked()
  await toggle.click()
  await expect(toggle).not.toBeChecked()
  await entry.getByRole('button', { name: 'Delete' }).click()
  await expect(entry).toHaveCount(0)
})
