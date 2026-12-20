// Regenerates every screenshot used by docs/user_guide.md and docs/developer_guide.md.
// Run: `npm run build && npm run screenshots`. tests/unit/test_docs.py fails if a guide
// references an image that this file does not produce, or if an image here is unused.
import { fileURLToPath } from 'node:url'

import { expect, test, type Locator, type Page } from '@playwright/test'

const fixture = (name: string) => fileURLToPath(new URL(`../../tests/fixtures/${name}`, import.meta.url))
const out = (name: string) => fileURLToPath(new URL(`../../docs/images/${name}`, import.meta.url))
const QUESTION =
  'Why did Q3 revenue dip in the Northeast region, visualize the monthly trend, and recommend whether to shift supplier allocation?'

const shot = (target: Page | Locator, name: string) =>
  'goto' in target ? target.screenshot({ path: out(name) }) : target.screenshot({ path: out(name) })

test('guide screenshots', async ({ page }) => {
  test.setTimeout(120_000)
  await page.goto('/')
  await expect(page.getByTestId('web-toggle')).toBeEnabled()
  await shot(page, 'workbench-empty.png')
  await shot(page.locator('header').first(), 'workspace-bar.png')

  await page.getByTestId('upload-input').setInputFiles(fixture('sample_sales.csv'))
  await expect(page.getByTestId('ingest-message')).toContainText('dataset')
  await page.getByTestId('upload-input').setInputFiles(fixture('sample_news.xml'))
  await expect(page.getByTestId('ingest-message')).toContainText('document')
  await expect(page.getByTestId('starter-chip').first()).toBeVisible()
  await shot(page.getByTestId('thread-chat'), 'auto-digest-home.png')
  await page.getByTestId('dataset-list').getByRole('button').first().click()
  await shot(page.getByTestId('sources-panel'), 'sources-panel.png')
  await page.getByTestId('dataset-list').getByRole('button').first().click()

  await page.getByTestId('prompt-input').fill(QUESTION)
  await shot(page.getByTestId('thread-chat'), 'ask-question.png')
  await page.getByRole('button', { name: 'Ask' }).click()

  const run = page.getByTestId('run-card').first()
  await expect(run.locator('[data-testid="timeline-step"][data-kind="tool"]').first()).toBeVisible({ timeout: 30_000 })
  await expect(run.getByTestId('run-status')).toHaveText('running')
  await shot(page, 'run-in-progress.png')

  const routing = run.locator('[data-testid="timeline-step"][data-kind="routing"]')
  await shot(routing, 'source-plan.png')

  const approval = run.getByTestId('approval-card')
  await expect(approval).toBeVisible({ timeout: 30_000 })
  await approval.scrollIntoViewIfNeeded()
  await shot(approval, 'approval-card.png')
  await expect(page.locator('[data-testid="view-card"][data-kind="chart"] canvas')).toBeVisible()
  await page.waitForTimeout(600) // let the chart's entry animation finish
  await shot(page.locator('[data-testid="view-card"]').first(), 'chart-view.png')

  const sql = run.locator('[data-testid="timeline-step"][data-kind="tool"]', { hasText: 'read-only SQL' })
  await sql.getByRole('button').first().click()
  await shot(sql, 'step-details.png')
  await sql.getByRole('button').first().click()

  await approval.getByRole('button', { name: 'Approve' }).click()
  await expect(run.getByTestId('run-status')).toHaveText('completed', { timeout: 30_000 })
  const answer = run.getByTestId('final-answer')
  await answer.scrollIntoViewIfNeeded()
  await shot(answer, 'final-answer.png')
  await shot(page, 'run-completed.png')

  await answer.getByTestId('citation').first().click()
  await shot(page.getByTestId('citation-popover'), 'citation-popover.png')
  await page.keyboard.press('Escape')
  await answer.getByTestId('trust-toggle').click()
  await expect(answer.getByTestId('trust-details')).toBeVisible()
  await shot(answer, 'trust-drawer.png')
  await answer.getByTestId('trust-toggle').click()

  await page.getByRole('button', { name: 'decisions' }).click()
  await page.getByText('Diversify Northeast logistics away from Acme').click()
  await expect(page.getByTestId('decision-evidence')).toBeVisible()
  await shot(page.getByTestId('decisions-log'), 'decisions-log.png')

  await run.getByTestId('endorse-query').click()
  await expect(run.getByTestId('endorse-message')).toBeVisible()
  await page.getByTestId('sources-tab-semantic').click()
  await page.getByRole('button', { name: '+ New' }).click()
  const form = page.getByTestId('semantic-form')
  await form.getByLabel('Name (e.g. net_revenue)').fill('net_revenue')
  await form.getByLabel('What it means').fill('Revenue after refunds; the headline sales figure.')
  await form.getByLabel('Dataset (optional)').fill('sample_sales')
  await form.getByLabel('SQL expression or query (optional)').fill('SUM(revenue)')
  await form.getByLabel('Synonyms, comma-separated').fill('net sales, sales')
  await form.getByRole('button', { name: 'Save' }).click()
  await expect(page.getByTestId('semantic-entry')).toHaveCount(2)
  await shot(page.getByTestId('semantic-panel'), 'semantic-panel.png')

  await page.goto('/docs')
  await expect(page.getByText('Omni-BI').first()).toBeVisible()
  await page.waitForTimeout(500)
  await shot(page, 'api-docs.png')
})
