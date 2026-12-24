import { fileURLToPath } from 'node:url'

import { expect, test, type Page } from '@playwright/test'

const fixture = (name: string) => fileURLToPath(new URL(`../../tests/fixtures/${name}`, import.meta.url))
const view = (page: Page, kind: string) => page.locator(`[data-testid="view-card"][data-kind="${kind}"]`)

async function expectNoHorizontalOverflow(page: Page) {
  const [scroll, inner] = await page.evaluate<number[]>('[document.documentElement.scrollWidth, window.innerWidth]')
  expect(scroll).toBeLessThanOrEqual(inner)
}

// The whole v0.2 scenario on a 390px phone inside the 3-destination Vernier UI, then desktop.
test('v0.2 scenario on a phone, then on desktop', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('mobile-nav')).toBeVisible()
  await expect(page.getByTestId('mobile-nav').getByRole('button')).toHaveCount(3)
  await expect(page.getByTestId('ask-surface')).toBeVisible()

  // 1. Data tab: upload data; define glossary metric "net_revenue".
  await page.getByTestId('nav-data').click()
  await page.getByTestId('upload-input').setInputFiles(fixture('sample_sales.csv'))
  await expect(page.getByTestId('ingest-message')).toContainText('1 dataset(s)')
  await page.getByTestId('upload-input').setInputFiles(fixture('sample_news.xml'))
  await expect(page.getByTestId('ingest-message')).toContainText('document(s)')
  const metric = await page.request.post('/v1/semantic', {
    data: {
      kind: 'metric',
      name: 'net_revenue',
      description: 'Revenue after refunds; this sample has none, so SUM(revenue).',
      dataset_name: 'sample_sales',
      sql_expression: 'SUM(revenue)',
      synonyms: ['net sales'],
    },
  })
  expect(metric.status()).toBe(201)
  await expectNoHorizontalOverflow(page)

  // 2. Workspace tab: AskSurface digest + starter chip transitions to WorkspaceSplit.
  await page.getByTestId('nav-workspace').click()
  await expect(page.getByTestId('digest-card')).toContainText('sample_sales')
  await expectNoHorizontalOverflow(page)
  await page.getByTestId('starter-chip').first().click()
  await expect(page.getByTestId('workspace-split')).toBeVisible()

  // Visuals stay front-and-center on top; thread lives in the mobile drawer.
  await expect(page.getByTestId('nav-badge-actions')).toHaveText('1', { timeout: 30_000 })
  await page.getByTestId('mobile-rail-handle').click()
  const sheet = page.getByTestId('mobile-rail-sheet')
  const run = sheet.getByTestId('run-card').first()
  const approval = run.getByTestId('approval-card')
  await expect(approval).toBeVisible({ timeout: 30_000 })
  await approval.getByRole('button', { name: 'Approve' }).click()
  await expect(run.getByTestId('run-status')).toHaveText('completed', { timeout: 30_000 })
  await expect(page.getByTestId('nav-badge-actions')).toHaveCount(0)

  // 3. Citations open in a sheet; X and Back button close it.
  const answer = run.getByTestId('final-answer')
  await answer.getByTestId('citation').first().click()
  await expect(page.getByTestId('bottom-sheet')).toBeVisible()
  await page.getByTestId('sheet-close').click()
  await expect(page.getByTestId('bottom-sheet')).toHaveCount(0)
  await answer.getByTestId('citation').first().click()
  await expect(page.getByTestId('bottom-sheet')).toBeVisible()
  await page.goBack()
  await expect(page.getByTestId('bottom-sheet')).toHaveCount(0)
  await page.getByTestId('mobile-rail-close').click()
  await expectNoHorizontalOverflow(page)

  // 4. InsightStage fits 390px cleanly for every view kind.
  await expect(page.getByTestId('kpi-strip').getByTestId('kpi-item')).toHaveCount(4)
  await expectNoHorizontalOverflow(page)

  const chart = view(page, 'chart')
  const label = chart.getByTestId('chart-readout-label')
  await expect(label).toHaveText('Dec')
  await chart.locator('canvas').first().click({ position: { x: 60, y: 90 } })
  await expect(label).not.toHaveText('Dec')
  const chip = chart.getByTestId('legend-chips').getByRole('button').first()
  await chip.click()
  await expect(chip).toHaveAttribute('aria-pressed', 'false')

  const table = view(page, 'table')
  await expect(table.getByTestId('table-card')).toHaveCount(6)
  await table.getByTestId('table-mode-toggle').click()
  await expect(table.getByTestId('table').getByRole('columnheader')).toHaveCount(4)
  await expect(table.getByTestId('pinned-cell').first()).toHaveCSS('position', 'sticky')

  const graph = view(page, 'graph')
  await expect(graph.getByTestId('ego-focal')).toContainText('Acme Logistics')
  await graph.getByTestId('ego-neighbor').filter({ hasText: 'Northeast' }).click()
  await expect(graph.getByTestId('ego-focal')).toContainText('Northeast')
  await expect(graph.getByTestId('ego-breadcrumb')).toContainText('Acme Logistics')

  await view(page, 'card_list').getByTestId('card-list-item').first().click()
  await expect(page.getByTestId('bottom-sheet')).toContainText('Acme Logistics')
  await page.getByTestId('sheet-close').click()
  await expect(view(page, 'comparison_matrix').getByTestId('comparison-matrix-compact')).toBeVisible()
  await expect(view(page, 'ego_explorer').getByTestId('ego-focal')).toContainText('Acme Logistics')
  await expectNoHorizontalOverflow(page)

  // 5. The anomaly's follow-up question prefills the prompt and opens the mobile thread drawer.
  await view(page, 'anomaly_card').getByTestId('suggested-prompt').click()
  await expect(page.getByTestId('mobile-rail-sheet')).toBeVisible()
  await expect(page.getByTestId('prompt-input')).toHaveValue('Which Northeast customers were hit hardest by the strike?')

  // 6. Desktop: AnalysisRail + InsightStage split, full graph canvas, popover citations, dark toggle.
  await page.setViewportSize({ width: 1280, height: 800 })
  await expect(page.getByTestId('mobile-nav')).toBeHidden()
  await expect(page.getByTestId('pane-rail')).toBeVisible()
  await expect(view(page, 'graph').getByTestId('graph')).toBeVisible()
  await expect(view(page, 'comparison_matrix').getByTestId('comparison-matrix')).toBeVisible()
  await expect(view(page, 'chart').getByTestId('chart-readout')).toHaveCount(0)
  await page.getByTestId('pane-rail').getByTestId('citation').first().click()
  await expect(page.getByTestId('citation-popover')).toBeVisible()
  await page.keyboard.press('Escape')

  await page.getByTestId('settings-menu-button').click()
  await page.getByTestId('theme-toggle').click()
  expect(await page.evaluate(() => document.documentElement.classList.contains('dark'))).toBe(true)
})
