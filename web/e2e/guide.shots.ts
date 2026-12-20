// Regenerates every screenshot used by docs/user_guide.md and docs/developer_guide.md.
// Run: `npm run build && npm run screenshots`. tests/unit/test_docs.py fails if a guide
// references an image that this file does not produce, or if an image here is unused.
// Project "guide" (1440×900, Northeast script) runs the first test; project "guide-v02"
// (390×844 phone, then 1440×900, the v0.2 script) runs the second. Each needs its own server.
import { fileURLToPath } from 'node:url'

import { expect, test, type Locator, type Page } from '@playwright/test'

import { openBoard, seedBoard } from './investigation_fixtures.ts'

const fixture = (name: string) => fileURLToPath(new URL(`../../tests/fixtures/${name}`, import.meta.url))
const out = (name: string) => fileURLToPath(new URL(`../../docs/images/${name}`, import.meta.url))
const QUESTION =
  'Why did Q3 revenue dip in the Northeast region, visualize the monthly trend, and recommend whether to shift supplier allocation?'

const shot = (target: Page | Locator, name: string) =>
  'goto' in target ? target.screenshot({ path: out(name) }) : target.screenshot({ path: out(name) })

test('guide screenshots', async ({ page }, info) => {
  test.skip(info.project.name !== 'guide', 'runs in the "guide" project')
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

test('v0.2 phone and desktop screenshots', async ({ page }, info) => {
  test.skip(info.project.name !== 'guide-v02', 'runs in the "guide-v02" project')
  test.setTimeout(120_000)
  const view = (kind: string) => page.locator(`[data-testid="view-card"][data-kind="${kind}"]`)
  await page.goto('/')
  await page.getByTestId('nav-sources').click()
  await page.getByTestId('upload-input').setInputFiles(fixture('sample_sales.csv'))
  await expect(page.getByTestId('ingest-message')).toContainText('dataset')
  await page.getByTestId('upload-input').setInputFiles(fixture('sample_news.xml'))
  await expect(page.getByTestId('ingest-message')).toContainText('document')
  const metric = await page.request.post('/v1/semantic', {
    data: { kind: 'metric', name: 'net_revenue', description: 'Revenue after refunds.', dataset_name: 'sample_sales', sql_expression: 'SUM(revenue)' },
  })
  expect(metric.status()).toBe(201)

  await page.getByTestId('nav-research').click()
  await expect(page.getByTestId('starter-chip').first()).toBeVisible()
  await shot(page, 'mobile-digest-home.png')

  await page.locator('[data-testid="starter-chip"][data-intent="hybrid"]').first().click()
  const run = page.getByTestId('run-card').first()
  const approval = run.getByTestId('approval-card')
  await expect(approval).toBeVisible({ timeout: 30_000 })
  await approval.getByRole('button', { name: 'Approve' }).click()
  await expect(run.getByTestId('run-status')).toHaveText('completed', { timeout: 30_000 })
  const answer = run.getByTestId('final-answer')
  await answer.getByTestId('trust-toggle').click() // phones: opens as a bottom sheet
  await expect(page.getByTestId('bottom-sheet').getByTestId('trust-details')).toBeVisible()
  await shot(page, 'mobile-trust-drawer.png')
  await page.getByTestId('sheet-close').click()

  await page.getByTestId('nav-canvas').click()
  await expect(view('chart').locator('canvas')).toBeVisible()
  await page.waitForTimeout(600) // let the chart's entry animation finish
  await view('chart').locator('canvas').first().click({ position: { x: 150, y: 90 } })
  await shot(page, 'mobile-canvas.png')
  await view('table').scrollIntoViewIfNeeded()
  await shot(view('table'), 'mobile-table-cards.png')
  await shot(view('graph'), 'mobile-ego-explorer.png')

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.getByTestId('pane-results').evaluate((el) => el.scrollTo(0, 0))
  await page.waitForTimeout(600)
  await shot(page, 'v02-desktop-canvas.png')
  await view('comparison_matrix').scrollIntoViewIfNeeded()
  await shot(view('comparison_matrix'), 'comparison-matrix.png')
})

test('v0.3 investigation desktop and phone screenshots', async ({ page, request }, info) => {
  test.skip(info.project.name !== 'guide-v03', 'runs in the "guide-v03" project')
  const fixture = await seedBoard(request, 'Regional service', 3)
  await openBoard(page, fixture.id, false)
  await expect(page.getByTestId('board-flow')).toHaveAttribute('aria-busy', 'false')
  await expect(page.getByTestId('board-layout-error')).toHaveCount(0)
  const card = page.locator(`[data-testid="board-entity-node"][data-entity-id="${fixture.blockId}"]`)
  await expect(card).toBeVisible()
  await shot(page, 'investigation-board.png')
  await card.click({ button: 'right' })
  await expect(page.getByTestId('manual-clip-card')).toBeVisible()
  await shot(page, 'paywall-manual-clip.png')
  await page.getByTestId('sheet-close').click()

  await page.setViewportSize({ width: 390, height: 844 })
  await openBoard(page, fixture.id, true)
  await page.getByLabel('Focal entity').selectOption(fixture.hub)
  await expect(page.getByTestId('ego-explorer')).toBeVisible()
  await shot(page, 'mobile-investigation-board.png')
  await page.getByLabel('Focal entity').selectOption(fixture.blockId)
  await page.getByRole('button', { name: 'Inspect entity' }).click()
  await expect(page.getByTestId('manual-clip-card')).toBeVisible()
  await shot(page, 'mobile-paywall-manual-clip.png')
})

test('v0.3 learning drawer desktop and phone screenshots', async ({ page }, info) => {
  test.skip(info.project.name !== 'guide-v03', 'runs in the "guide-v03" project')
  await page.goto('/')
  await page.getByTestId('upload-input').setInputFiles(fixture('sample_sales.csv'))
  await expect(page.getByTestId('ingest-message')).toContainText('dataset')
  await page.getByTestId('upload-input').setInputFiles(fixture('sample_news.xml'))
  await expect(page.getByTestId('ingest-message')).toContainText('document')
  await page.getByTestId('prompt-input').fill(QUESTION)
  await page.getByRole('button', { name: 'Ask' }).click()
  const run = page.getByTestId('run-card').first()
  const approval = run.getByTestId('approval-card')
  await expect(approval).toBeVisible({ timeout: 30_000 })
  await approval.getByRole('textbox').fill('Verify disruptions against the carrier notice before exporting.')
  await approval.getByRole('button', { name: 'Reject' }).click()
  await expect(run.getByTestId('run-status')).toHaveText('completed')
  await run.getByTestId('endorse-query').click()
  await expect(run.getByTestId('endorse-message')).toContainText('Saved as endorsed query')
  await page.getByTestId('learning-open').click()
  const drawer = page.getByTestId('learning-drawer')
  await expect(drawer.getByText('Verify disruptions against the carrier notice before exporting.')).toBeVisible()
  await shot(page, 'learning-drawer.png')
  await page.setViewportSize({ width: 390, height: 844 })
  await shot(page, 'mobile-learning-drawer.png')
})
