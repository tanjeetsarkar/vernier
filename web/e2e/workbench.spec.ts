import { fileURLToPath } from 'node:url'

import { expect, test } from '@playwright/test'

const fixture = (name: string) => fileURLToPath(new URL(`../../tests/fixtures/${name}`, import.meta.url))
const QUESTION =
  'Why did Q3 revenue dip in the Northeast region, visualize the monthly trend, and recommend whether to shift supplier allocation?'

test('upload data, watch a live investigation, approve the export', async ({ page }) => {
  await page.goto('/')

  // 1. Bring data in through the UI.
  await page.getByTestId('upload-input').setInputFiles(fixture('sample_sales.csv'))
  await expect(page.getByTestId('ingest-message')).toContainText('1 dataset(s)')
  await page.getByTestId('upload-input').setInputFiles(fixture('sample_news.xml'))
  await expect(page.getByTestId('ingest-message')).toContainText('document(s)')
  await expect(page.getByTestId('dataset-list')).toContainText('sample_sales')

  // The empty thread is never blank: an instant digest and data-aware starter questions.
  await expect(page.getByTestId('digest-card')).toContainText('sample_sales: 96 rows')
  await expect(page.getByTestId('digest-card').getByTestId('kpi-item')).toHaveCount(4)
  await expect(page.locator('[data-testid="starter-chip"][data-intent="hybrid"]').first()).toContainText('revenue')

  // 2. Ask; progress is visible while the run is still working.
  await page.getByTestId('prompt-input').fill(QUESTION)
  await page.getByRole('button', { name: 'Ask' }).click()
  const run = page.getByTestId('run-card').first()
  await expect(run.getByTestId('now-doing')).toBeVisible()
  await expect(run.getByTestId('run-status')).toHaveText('running')

  // 3. The routing step explains where the app decided to look, and why.
  const plan = run.getByTestId('source-plan')
  await expect(plan).toContainText('sample_sales')
  await expect(plan).toContainText('quantitative')

  // 4. Live tool steps stream in, a chart renders, and the export waits for approval.
  await expect(run.locator('[data-testid="timeline-step"][data-kind="tool"]')).toHaveCount(5, { timeout: 30_000 })
  await expect(page.locator('[data-testid="view-card"][data-kind="chart"] canvas')).toBeVisible()
  const approval = run.getByTestId('approval-card')
  await expect(approval).toContainText('Exporting the decision brief')
  await expect(run.getByTestId('run-status')).toHaveText('awaiting approval')

  await approval.getByRole('button', { name: 'Approve' }).click()
  await expect(run.getByTestId('run-status')).toHaveText('completed', { timeout: 30_000 })
  await expect(approval).toContainText('approved')
  await expect(run.locator('[data-testid="timeline-step"][data-kind="action"]').last()).toContainText('Exported dec_')

  // 5. The answer cites real sources; the decision is in the audit log with its evidence.
  const answer = run.getByTestId('final-answer')
  await expect(answer.getByTestId('citation')).toHaveCount(2)
  await expect(answer).toContainText('sample_sales')

  // Trust: freshness strip, the calculation drawer with the exact SQL, and a passage per pill.
  await expect(answer.getByTestId('freshness-strip')).toContainText('sample_sales')
  await answer.getByTestId('trust-toggle').click()
  await expect(answer.getByTestId('trust-sql').first()).toContainText('SELECT')
  await expect(page.locator('[data-testid="view-card"][data-kind="chart"]').getByTestId('freshness-strip')).toBeVisible()
  await answer.getByTestId('citation').first().click()
  await expect(page.getByTestId('citation-popover')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('citation-popover')).toHaveCount(0)
  await page.getByRole('button', { name: 'decisions' }).click()
  await page.getByText('Diversify Northeast logistics away from Acme').click()
  await expect(page.getByTestId('decision-evidence')).toContainText('dataset')
  await expect(page.getByTestId('decision-evidence')).toContainText('document')

  // 6. Endorse the run's SQL; it lands in the workspace glossary for future questions.
  await run.getByTestId('endorse-query').click()
  await expect(run.getByTestId('endorse-message')).toContainText('Saved as endorsed query')
  await page.getByTestId('sources-tab-semantic').click()
  await expect(page.getByTestId('semantic-list')).toContainText('Endorsed query')
})

test('define, endorse, and remove a glossary metric', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('sources-tab-semantic').click()
  await page.getByRole('button', { name: '+ New' }).click()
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
