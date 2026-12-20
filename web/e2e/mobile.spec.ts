import { fileURLToPath } from 'node:url'

import { expect, test, type Page } from '@playwright/test'

const fixture = (name: string) => fileURLToPath(new URL(`../../tests/fixtures/${name}`, import.meta.url))
const view = (page: Page, kind: string) => page.locator(`[data-testid="view-card"][data-kind="${kind}"]`)

async function expectNoHorizontalOverflow(page: Page) {
  // A string expression: the e2e tsconfig has no DOM lib.
  const [scroll, inner] = await page.evaluate<number[]>('[document.documentElement.scrollWidth, window.innerWidth]')
  expect(scroll).toBeLessThanOrEqual(inner)
}

// The whole v0.2 scenario on a 390px phone (one scripted run), then the same views on desktop.
test('v0.2 scenario on a phone, then on desktop', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('mobile-nav')).toBeVisible()
  await expect(page.getByTestId('pane-research')).toBeVisible()
  await expect(page.getByTestId('pane-sources')).toBeHidden()

  // 1. Sources tab: upload data; a glossary metric gives "net revenue" a governed meaning.
  await page.getByTestId('nav-sources').click()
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

  // 2. Research tab: the digest, then one tap on a starter question.
  await page.getByTestId('nav-research').click()
  await expect(page.getByTestId('digest-card')).toContainText('sample_sales')
  await expectNoHorizontalOverflow(page)
  await page.locator('[data-testid="starter-chip"][data-intent="hybrid"]').first().click()
  const run = page.getByTestId('run-card').first()
  const approval = run.getByTestId('approval-card')
  await expect(approval).toBeVisible({ timeout: 30_000 })
  await expect(page.getByTestId('nav-badge-research')).toHaveText('1')
  await expect(page.getByTestId('nav-badge-canvas')).toBeVisible()
  await approval.getByRole('button', { name: 'Approve' }).click()
  await expect(run.getByTestId('run-status')).toHaveText('completed', { timeout: 30_000 })
  await expect(page.getByTestId('nav-badge-research')).toHaveCount(0)

  // 3. Citations open in a bottom sheet; X and the browser Back button both close it.
  const answer = run.getByTestId('final-answer')
  await answer.getByTestId('citation').first().click()
  await expect(page.getByTestId('bottom-sheet')).toBeVisible()
  await page.getByTestId('sheet-close').click()
  await expect(page.getByTestId('bottom-sheet')).toHaveCount(0)
  await answer.getByTestId('citation').first().click()
  await expect(page.getByTestId('bottom-sheet')).toBeVisible()
  await page.goBack()
  await expect(page.getByTestId('bottom-sheet')).toHaveCount(0)
  await expectNoHorizontalOverflow(page)

  // 4. Canvas tab: every view kind fits 390px.
  await page.getByTestId('nav-canvas').click()
  await expect(page.getByTestId('nav-badge-canvas')).toHaveCount(0)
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

  // 5. The anomaly's follow-up question prefills the prompt on the Research tab.
  await view(page, 'anomaly_card').getByTestId('suggested-prompt').click()
  await expect(page.getByTestId('pane-research')).toBeVisible()
  await expect(page.getByTestId('prompt-input')).toHaveValue('Which Northeast customers were hit hardest by the strike?')

  // 6. Desktop: three panes, full graph canvas, full-width table, popover citations.
  await page.setViewportSize({ width: 1280, height: 800 })
  await expect(page.getByTestId('mobile-nav')).toBeHidden()
  await expect(page.getByTestId('pane-sources')).toBeVisible()
  await expect(view(page, 'graph').getByTestId('graph')).toBeVisible()
  await expect(view(page, 'comparison_matrix').getByTestId('comparison-matrix')).toBeVisible()
  await expect(view(page, 'chart').getByTestId('chart-readout')).toHaveCount(0)
  await answer.getByTestId('citation').first().click()
  await expect(page.getByTestId('citation-popover')).toBeVisible()
})
