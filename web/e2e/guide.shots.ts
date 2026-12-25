// Regenerates the curated screenshots used by docs/user_guide.md and docs/developer_guide.md.
// Run: `cd web && npm run build && npm run screenshots`. tests/unit/test_docs.py enforces exact
// sync between this file, docs/images/*.png, and the Markdown guides.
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
  await expect(page.getByTestId('ask-surface')).toBeVisible()
  await shot(page, 'workbench-empty.png')
  await shot(page.locator('header').first(), 'workspace-bar.png')

  await page.getByTestId('ask-upload-input').setInputFiles(fixture('sample_sales.csv'))
  await expect(page.getByTestId('ask-ingest-pill')).toContainText('Validated')
  await page.getByTestId('ask-upload-input').setInputFiles(fixture('sample_news.xml'))
  await expect(page.getByTestId('ask-ingest-pill')).toContainText('Indexed')
  await expect(page.getByTestId('starter-chip').first()).toBeVisible()
  await shot(page.getByTestId('ask-surface'), 'auto-digest-home.png')

  await page.getByTestId('nav-tab-data').click()
  await page.getByTestId('dataset-list').getByRole('button').first().click()
  await shot(page.getByTestId('data-hub'), 'sources-panel.png')
  await page.getByTestId('nav-tab-workspace').click()

  await page.getByTestId('prompt-input').fill(QUESTION)
  await page.getByRole('button', { name: 'Ask' }).click()
  const run = page.getByTestId('run-card').first()
  const approval = run.getByTestId('approval-card')
  await expect(approval).toBeVisible({ timeout: 30_000 })
  await approval.getByRole('button', { name: 'Approve' }).click()
  await expect(run.getByTestId('run-status')).toHaveText('completed', { timeout: 30_000 })
  await page.waitForTimeout(600)
  await shot(page, 'run-completed.png')

  // v1.1 Extensions Catalog slide-over
  await page.getByTestId('extensions-open').click()
  await expect(page.getByTestId('extensions-section-packs')).toBeVisible()
  await shot(page, 'extensions-catalog.png')
  await page.getByTestId('sheet-close').click()

  // v1.1 Focal Radial Ontology Explorer (seeded via route mock because mock LLM skips auto-extraction)
  const ts = '2026-12-25T10:00:00Z'
  await page.route('**/v1/projects/*/ontology*', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        project_id: 'prj_default',
        focal_node_id: 'subject:northeast_sales',
        total_nodes: 5,
        showing_count: 5,
        cross_project_links: [],
        nodes: [
          { node_id: 'subject:northeast_sales', project_id: 'prj_default', label: 'Northeast Q3 Sales', entity_type: 'Subject', aliases: [], summary: 'Q3 revenue dropped 24.6% due to port delays.', source_ids: ['ds_1', 'doc_1'], report_block_ids: ['exec_summary'], mention_count: 6, updated_at: ts },
          { node_id: 'organization:acme_logistics', project_id: 'prj_default', label: 'Acme Logistics', entity_type: 'Organization', aliases: ['Acme'], summary: 'Primary Northeast carrier.', source_ids: ['doc_1'], report_block_ids: [], mention_count: 4, updated_at: ts },
          { node_id: 'competitor:harbor_freight_co', project_id: 'prj_default', label: 'Harbor Freight Co', entity_type: 'Competitor', aliases: [], summary: 'Alternative regional carrier.', source_ids: ['doc_1'], report_block_ids: [], mention_count: 2, updated_at: ts },
          { node_id: 'risk:port_strike', project_id: 'prj_default', label: 'Dockworker Strike', entity_type: 'Risk', aliases: [], summary: 'Delayed July-August fulfilment.', source_ids: ['doc_1'], report_block_ids: ['pros_cons'], mention_count: 3, updated_at: ts },
          { node_id: 'strength:demand_stability', project_id: 'prj_default', label: 'Stable Baseline Demand', entity_type: 'Strength', aliases: [], summary: 'Other territories grew steadily in Q3.', source_ids: ['ds_1'], report_block_ids: ['pros_cons'], mention_count: 2, updated_at: ts },
        ],
        edges: [
          { edge_id: 'e1', project_id: 'prj_default', source_node_id: 'subject:northeast_sales', target_node_id: 'organization:acme_logistics', relation: 'MADE_BY', evidence_quote: 'Acme Logistics handles primary Northeast deliveries.', source_id: 'doc_1', confidence: 0.9, created_at: ts },
          { edge_id: 'e2', project_id: 'prj_default', source_node_id: 'subject:northeast_sales', target_node_id: 'competitor:harbor_freight_co', relation: 'ALTERNATIVE_TO', evidence_quote: 'Alternative regional carriers remain available.', source_id: 'doc_1', confidence: 0.85, created_at: ts },
          { edge_id: 'e3', project_id: 'prj_default', source_node_id: 'subject:northeast_sales', target_node_id: 'risk:port_strike', relation: 'HAS_RISK', evidence_quote: 'Dockworker strike disrupted Q3 shipments.', source_id: 'doc_1', confidence: 0.95, created_at: ts },
          { edge_id: 'e4', project_id: 'prj_default', source_node_id: 'subject:northeast_sales', target_node_id: 'strength:demand_stability', relation: 'HAS_STRENGTH', evidence_quote: 'Midwest and Southeast grew steadily in Q3.', source_id: 'ds_1', confidence: 0.9, created_at: ts },
        ],
      }),
    }),
  )
  await page.getByTestId('stage-mode-ontology').click()
  await expect(page.getByTestId('ontology-canvas')).toBeVisible()
  await expect(page.getByTestId('ontology-node-card')).toHaveCount(5)
  await page.waitForTimeout(400)
  await shot(page, 'ontology-canvas.png')
  await page.unroute('**/v1/projects/*/ontology*')

  await page.getByTestId('nav-tab-actions').click()
  await page.getByText('Diversify Northeast logistics away from Acme').click()
  await expect(page.getByTestId('decision-evidence')).toBeVisible()
  await shot(page.getByTestId('decisions-log'), 'decisions-log.png')

  await page.goto('/docs')
  await expect(page.getByText('Omni-BI').first()).toBeVisible()
  await page.waitForTimeout(500)
  await shot(page, 'api-docs.png')
})

test('v0.2 phone screenshot', async ({ page }, info) => {
  test.skip(info.project.name !== 'guide-v02', 'runs in the "guide-v02" project')
  test.setTimeout(120_000)
  const view = (kind: string) => page.locator(`[data-testid="view-card"][data-kind="${kind}"]`)
  await page.goto('/')
  await page.getByTestId('nav-data').click()
  await page.getByTestId('upload-input').setInputFiles(fixture('sample_sales.csv'))
  await expect(page.getByTestId('ingest-message')).toContainText('dataset')
  await page.getByTestId('upload-input').setInputFiles(fixture('sample_news.xml'))
  await expect(page.getByTestId('ingest-message')).toContainText('document')
  const metric = await page.request.post('/v1/semantic', {
    data: { kind: 'metric', name: 'net_revenue', description: 'Revenue after refunds.', dataset_name: 'sample_sales', sql_expression: 'SUM(revenue)' },
  })
  expect(metric.status()).toBe(201)

  await page.getByTestId('nav-workspace').click()
  await page.getByTestId('starter-chip').first().click()
  await page.getByTestId('mobile-rail-handle').click()
  const run = page.getByTestId('mobile-rail-sheet').getByTestId('run-card').first()
  const approval = run.getByTestId('approval-card')
  await expect(approval).toBeVisible({ timeout: 30_000 })
  await approval.getByRole('button', { name: 'Approve' }).click()
  await expect(run.getByTestId('run-status')).toHaveText('completed', { timeout: 30_000 })
  await page.getByTestId('mobile-rail-close').click()

  await expect(view('chart').locator('canvas')).toBeVisible()
  await page.waitForTimeout(600)
  await view('chart').locator('canvas').first().click({ position: { x: 150, y: 90 } })
  await shot(page, 'mobile-canvas.png')
})

test('v0.3 board and learning screenshots', async ({ page, request }, info) => {
  test.skip(info.project.name !== 'guide-v03', 'runs in the "guide-v03" project')
  const boardFixture = await seedBoard(request, 'Regional service', 3)
  await openBoard(page, boardFixture.id, false)
  await expect(page.getByTestId('board-flow')).toHaveAttribute('aria-busy', 'false')
  await expect(page.getByTestId('board-layout-error')).toHaveCount(0)
  await shot(page, 'investigation-board.png')

  await page.goto('/')
  await page.getByTestId('ask-upload-input').setInputFiles(fixture('sample_sales.csv'))
  await expect(page.getByTestId('ask-ingest-pill')).toContainText('Validated')
  await page.getByTestId('ask-upload-input').setInputFiles(fixture('sample_news.xml'))
  await expect(page.getByTestId('ask-ingest-pill')).toContainText('Indexed')
  await page.getByTestId('prompt-input').fill(QUESTION)
  await page.getByRole('button', { name: 'Ask' }).click()
  const run = page.getByTestId('run-card').first()
  const approval = run.getByTestId('approval-card')
  await expect(approval).toBeVisible({ timeout: 30_000 })
  await approval.getByRole('textbox').fill('Verify disruptions against the carrier notice before exporting.')
  await approval.getByRole('button', { name: 'Reject' }).click()
  await expect(run.getByTestId('run-status')).toHaveText('completed')
  await run.getByTestId('endorse-query').click()
  await expect(run.getByTestId('endorse-message')).toContainText('Saved as trusted metric')
  await page.getByTestId('settings-menu-button').click()
  await page.getByTestId('learning-open').click()
  const drawer = page.getByTestId('learning-drawer')
  await expect(drawer.getByText('Verify disruptions against the carrier notice before exporting.')).toBeVisible()
  await shot(page, 'learning-drawer.png')
})
