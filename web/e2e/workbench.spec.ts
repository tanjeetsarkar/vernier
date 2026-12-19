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
  await page.getByRole('button', { name: 'decisions' }).click()
  await page.getByText('Diversify Northeast logistics away from Acme').click()
  await expect(page.getByTestId('decision-evidence')).toContainText('dataset')
  await expect(page.getByTestId('decision-evidence')).toContainText('document')
})
