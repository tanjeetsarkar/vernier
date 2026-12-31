// Regenerates the curated screenshots used by docs/user_guide.md and docs/developer_guide.md.
// Run: `cd web && npm run build && npm run screenshots`. tests/unit/test_docs.py enforces exact
// sync between this file, docs/images/*.png, and the Markdown guides.
import { fileURLToPath } from 'node:url'

import { expect, test, type Locator, type Page } from '@playwright/test'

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
  await expect(page.getByTestId('starter-pack-gallery')).toBeVisible()
  await shot(page.getByTestId('starter-pack-gallery'), 'starter-pack-gallery.png')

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

  // v1.1 Extensions Catalog slide-over (Admin view) + v2.1 Phase 5 Visual Builders
  await page.getByTestId('extensions-open').click()
  await expect(page.getByTestId('extensions-section-packs')).toBeVisible()
  await shot(page, 'extensions-catalog.png')
  await page.getByTestId('pack-builder-open').click()
  await expect(page.getByTestId('pack-builder-modal')).toBeVisible()
  await page.getByTestId('pack-name-input').fill('Climate & Grid Storage')
  await page.waitForTimeout(200)
  await shot(page, 'research-pack-builder.png')
  await page.getByRole('button', { name: 'Close Research Pack Builder' }).click()
  await page.getByTestId('extensions-tab-skills').click()
  await page.getByTestId('playbook-builder-open').click()
  await expect(page.getByTestId('playbook-builder-modal')).toBeVisible()
  await page.getByTestId('playbook-name-input').fill('Vendor Duplicate Audit')
  await page.getByTestId('playbook-desc-input').fill('Detect shared director addresses and single-bid clusters.')
  await page.getByTestId('playbook-test-button').click()
  await expect(page.getByTestId('playbook-dryrun-result')).toBeVisible()
  await page.waitForTimeout(200)
  await shot(page, 'playbook-builder-modal.png')
  await page.getByRole('button', { name: 'Close Playbook Builder' }).click()
  await page.getByTestId('sheet-close').click()

  // v1.2 Admin Console + v2.1 Classified Settings Workspace
  await page.getByTestId('settings-menu-button').click()
  await expect(page.getByTestId('admin-panel-open')).toBeVisible()
  await page.getByTestId('admin-panel-open').click()
  await expect(page.getByTestId('admin-usage-view')).toBeVisible()
  await shot(page, 'admin-panel.png')
  await page.getByTestId('settings-nav-limits').click()
  await expect(page.getByTestId('settings-workspace')).toBeVisible()
  await page.waitForTimeout(200)
  await shot(page, 'settings-workspace.png')
  await page.getByTestId('nav-tab-workspace').click()

  // v1.2 Extensions Catalog read-only Admin lockouts (Analyst view)
  await page.route('**/v1/auth/me*', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        user_id: 'bob',
        subject: 'bob',
        email: 'bob@company.com',
        role: 'analyst',
        groups: ['analyst'],
        auth_mode: 'forward_auth',
        capabilities: ['intelligence:read', 'report:export', 'research:run', 'data:write', 'packs:write'],
      }),
    }),
  )
  await page.route('**/v1/extensions', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        research_packs: [
          {
            pack_id: 'general',
            name: 'General Intelligence',
            description: 'Broad multi-angle research across sources and metrics.',
            trigger_keywords: [],
            default_facets: ['Overview', 'Key Metrics', 'Alternatives', 'Risks'],
            entity_types: ['Subject', 'Organization', 'Metric', 'Risk'],
            relation_types: ['COMPETES_WITH', 'HAS_RISK'],
            suggested_transforms: [],
            enabled: true,
            is_builtin: true,
          },
        ],
        connectors: [
          { id: 'local_files', name: 'Local Files (CSV / Parquet / JSON)', description: 'Drop spreadsheets or JSON directly into a project.', status: 'ready', status_label: 'Ready', config_hint: '' },
          { id: 'web_rss', name: 'Web & RSS Monitors', description: 'Track public web pages and RSS/Atom feeds.', status: 'ready', status_label: 'Ready', config_hint: '' },
          { id: 'dlt_connectors', name: 'dlt Connectors (Postgres, REST, GitHub, Stripe)', description: 'Incremental pipelines into Silver Parquet tables.', status: 'optional', status_label: 'Optional profile', config_hint: '' },
        ],
        mcp_servers: [{ name: 'crm_readonly', url: '', allowed_tools: ['lookup_account'], discovered_tools: ['mcp_crm_readonly_lookup_account'], enabled: true }],
        actions: [
          { id: 'workflows', name: 'n8n / Windmill Workflows', description: 'Trigger signed downstream webhooks after human approval.', configured: false, requires_approval: true, config_hint: '' },
          { id: 'notifications', name: 'Apprise Notifications', description: 'Send alerts once approved.', configured: true, requires_approval: true, config_hint: '' },
        ],
      }),
    }),
  )
  await page.reload()
  await expect(page.getByTestId('extensions-open')).toBeVisible()
  await page.getByTestId('extensions-open').click()
  await expect(page.getByText('crm_readonly', { exact: true })).toBeVisible()
  await expect(page.getByTestId('mcp-test-form')).toHaveCount(0)
  await shot(page, 'extensions-analyst-lockout.png')
  await page.getByTestId('sheet-close').click()
  await page.unroute('**/v1/auth/me*')
  await page.unroute('**/v1/extensions')
  await page.reload()
  await expect(page.getByTestId('stage-mode-ontology')).toBeVisible()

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

  // v2.1 Phase 3: Report Outline / Blueprint Drawer, Diverse Rich Visualizations, and Diff View
  const bpTs = '2026-12-30T10:00:00Z'
  await page.route('**/v1/projects/*/report/blueprint', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        report_id: 'rpt_demo_v21',
        project_id: 'prj_default',
        title: 'Northeast Supply & Revenue Dossier',
        pack_id: 'general',
        version: 2,
        max_slots: 10,
        evolution_log: [],
        updated_at: bpTs,
        slots: [
          { slot_id: 'exec_summary', title: 'Executive Summary', purpose: 'Top-line synthesis and headline takeaway across all evidence.', order: 0, allowed_block_kinds: ['executive_summary'], preferred_viz_types: [], merge_policy: 'merge_in_place', locked: true, status: 'populated', summary: 'Q3 revenue fell 24.6% in Northeast due to port strike delays.' },
          { slot_id: 'key_metrics', title: 'Key Metrics', purpose: 'Headline KPIs, quantitative counts, and target benchmarks.', order: 1, allowed_block_kinds: ['kpi_strip'], preferred_viz_types: ['kpi_sparkline_grid', 'bullet'], merge_policy: 'replace', locked: false, status: 'updated', summary: 'Q3 Revenue $1.42M; Margin 34.2%; On-Time Rate 78%.' },
          { slot_id: 'visual_analysis', title: 'Trends & Variance Analysis', purpose: 'Multi-chart variance bridge, supplier flow, and regional heatmaps.', order: 2, allowed_block_kinds: ['chart', 'narrative_section'], preferred_viz_types: ['waterfall', 'sankey', 'heatmap'], merge_policy: 'merge_in_place', locked: false, status: 'updated', summary: 'Waterfall bridge, Sankey carrier flow, and regional heatmap.' },
          { slot_id: 'comparison_and_entities', title: 'Carriers & Connections', purpose: 'Carrier matrix and entity relationship graph.', order: 3, allowed_block_kinds: ['comparison_matrix', 'ontology_snapshot'], preferred_viz_types: ['comparison_matrix', 'network_graph'], merge_policy: 'merge_in_place', locked: false, status: 'populated', summary: 'Compares Acme Logistics vs Harbor Freight Co.' },
          { slot_id: 'timeline_events', title: 'Disruption Chronology', purpose: 'Chronological Gantt view of strike and recovery milestones.', order: 4, allowed_block_kinds: ['chart', 'narrative_section'], preferred_viz_types: ['timeline_gantt'], merge_policy: 'append_subpoint', locked: false, status: 'updated', summary: 'Tracks July–October mitigation milestones.' },
        ],
      }),
    }),
  )
  await page.route('**/v1/projects/*/report/diffs*', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify([
        {
          id: 'dif_demo_v2',
          report_id: 'rpt_demo_v21',
          from_version: 1,
          to_version: 2,
          run_id: 'run_demo_2',
          trigger_reason: 'user_run',
          summary: 'Updated Key Metrics & Trends; staged 1 suggestion for locked Executive Summary.',
          created_at: bpTs,
          block_diffs: [
            {
              slot_id: 'exec_summary',
              block_id: 'exec_summary',
              title: 'Executive Summary',
              change_type: 'locked_suggestion',
              before_excerpt: 'Q3 revenue dipped 24.6% in Northeast due to port delays.',
              after_excerpt: 'Q3 revenue dipped 24.6% (-$460k); shifting 35% of volume to Harbor Freight cuts lead-time variance by 42%.',
              kpi_deltas: [],
              new_source_ids: ['ds_sample_sales', 'doc_port_notice'],
              why_changed: 'Slot is locked; new carrier mitigation findings staged for editor review.',
              status: 'pending',
            },
            {
              slot_id: 'key_metrics',
              block_id: 'kpi_strip',
              title: 'Key Metrics',
              change_type: 'updated',
              before_excerpt: 'Q3 Revenue: $1.88M; On-Time Rate: 91%',
              after_excerpt: 'Q3 Revenue: $1.42M; On-Time Rate: 78%',
              kpi_deltas: [
                { label: 'Q3 Revenue', before: '$1.88M', after: '$1.42M', delta_pct: -24.5 },
                { label: 'On-Time Rate', before: '91%', after: '78%', delta_pct: -14.3 },
                { label: 'Alt Carrier Savings', before: '$0', after: '$120k', delta_pct: 100 },
              ],
              new_source_ids: ['ds_sample_sales'],
              why_changed: 'Recomputed Q3 totals after adding August port-delay dataset.',
              status: 'applied',
            },
            {
              slot_id: 'visual_analysis',
              block_id: 'primary_chart',
              title: 'Trends & Variance Analysis',
              change_type: 'updated',
              before_excerpt: 'Single regional bar chart.',
              after_excerpt: '3 charts: Revenue Variance Bridge (waterfall), Carrier Allocation Flow (sankey), Regional Performance Heatmap (heatmap).',
              kpi_deltas: [],
              new_source_ids: ['ds_sample_sales'],
              why_changed: 'Honored slot preferred_viz_types pinned in Report Outline.',
              status: 'applied',
            },
          ],
        },
      ]),
    }),
  )
  await page.route('**/v1/projects/*/report/diff?*', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        id: 'dif_demo_v2',
        report_id: 'rpt_demo_v21',
        from_version: 1,
        to_version: 2,
        run_id: 'run_demo_2',
        trigger_reason: 'user_run',
        summary: 'Updated Key Metrics & Trends; staged 1 suggestion for locked Executive Summary.',
        created_at: bpTs,
        block_diffs: [
          {
            slot_id: 'exec_summary',
            block_id: 'exec_summary',
            title: 'Executive Summary',
            change_type: 'locked_suggestion',
            before_excerpt: 'Q3 revenue dipped 24.6% in Northeast due to port delays.',
            after_excerpt: 'Q3 revenue dipped 24.6% (-$460k); shifting 35% of volume to Harbor Freight cuts lead-time variance by 42%.',
            kpi_deltas: [],
            new_source_ids: ['ds_sample_sales', 'doc_port_notice'],
            why_changed: 'Slot is locked; new carrier mitigation findings staged for editor review.',
            status: 'pending',
          },
          {
            slot_id: 'key_metrics',
            block_id: 'kpi_strip',
            title: 'Key Metrics',
            change_type: 'updated',
            before_excerpt: 'Q3 Revenue: $1.88M; On-Time Rate: 91%',
            after_excerpt: 'Q3 Revenue: $1.42M; On-Time Rate: 78%',
            kpi_deltas: [
              { label: 'Q3 Revenue', before: '$1.88M', after: '$1.42M', delta_pct: -24.5 },
              { label: 'On-Time Rate', before: '91%', after: '78%', delta_pct: -14.3 },
            ],
            new_source_ids: ['ds_sample_sales'],
            why_changed: 'Recomputed Q3 totals after adding August port-delay dataset.',
            status: 'applied',
          },
          {
            slot_id: 'visual_analysis',
            block_id: 'primary_chart',
            title: 'Trends & Variance Analysis',
            change_type: 'updated',
            before_excerpt: 'Single regional bar chart.',
            after_excerpt: '3 charts: Revenue Variance Bridge (waterfall), Carrier Allocation Flow (sankey), Regional Performance Heatmap (heatmap).',
            kpi_deltas: [],
            new_source_ids: ['ds_sample_sales'],
            why_changed: 'Honored slot preferred_viz_types pinned in Report Outline.',
            status: 'applied',
          },
        ],
      }),
    }),
  )
  await page.route('**/v1/projects/*/report/versions', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify([
        { report_id: 'rpt_demo_v21', version: 1, changed_block_ids: ['exec_summary', 'key_metrics'], patch_summary: [], run_id: 'run_1', created_at: bpTs },
        { report_id: 'rpt_demo_v21', version: 2, changed_block_ids: ['key_metrics', 'primary_chart'], patch_summary: [], run_id: 'run_2', created_at: bpTs },
      ]),
    }),
  )
  await page.route('**/v1/projects/*/report', (route) => {
    if (route.request().url().includes('/report/')) return route.continue()
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        report_id: 'rpt_demo_v21',
        project_id: 'prj_default',
        title: 'Northeast Supply & Revenue Dossier',
        subject: 'Northeast Logistics',
        pack_id: 'general',
        version: 2,
        covered_facets: ['Revenue', 'Logistics', 'Carriers', 'Risk'],
        updated_at: bpTs,
        blocks: [
          {
            block_id: 'exec_summary',
            slot_id: 'exec_summary',
            kind: 'executive_summary',
            title: 'Executive Summary',
            order: 0,
            locked: true,
            payload: { markdown: 'Northeast Q3 revenue dipped **24.6%** during dockworker strike delays affecting Acme Logistics deliveries [ds_1]. Diversifying 35% of freight toward Harbor Freight Co reduces disruption exposure.' },
            rich_viz_specs: [],
            source_ids: ['ds_1'],
            updated_in_version: 1,
          },
          {
            block_id: 'kpi_strip',
            slot_id: 'key_metrics',
            kind: 'kpi_strip',
            title: 'Key Metrics',
            order: 1,
            locked: false,
            payload: {
              items: [
                { label: 'Q3 Revenue ($k)', value: '$1,420k', raw_value: 1420, delta_label: '-24.5% QoQ', status: 'negative' },
                { label: 'Midwest Revenue ($k)', value: '$1,910k', raw_value: 1910, delta_label: '+6.2% QoQ', status: 'positive' },
                { label: 'Southeast Revenue ($k)', value: '$1,680k', raw_value: 1680, delta_label: '+4.8% QoQ', status: 'positive' },
                { label: 'West Revenue ($k)', value: '$1,540k', raw_value: 1540, delta_label: '+2.1% QoQ', status: 'neutral' },
              ],
            },
            rich_viz_specs: [
              {
                viz_id: 'rv_kpi_bullet',
                viz_type: 'bullet',
                title: 'Regional Revenue vs Target ($k)',
                data: [
                  { label: 'Northeast', value: 1420, target: 1850 },
                  { label: 'Midwest', value: 1910, target: 1800 },
                  { label: 'Southeast', value: 1680, target: 1620 },
                  { label: 'West', value: 1540, target: 1550 },
                ],
                encoding: { x: 'label', y: 'value', target: 'target' },
                backing_sql: 'SELECT region, SUM(revenue)/1000 AS value FROM sample_sales GROUP BY region',
                snapshot_id: 'snap_2026_q3',
                source_ids: ['ds_1'],
              },
            ],
            source_ids: ['ds_1'],
            updated_in_version: 2,
          },
          {
            block_id: 'primary_chart',
            slot_id: 'visual_analysis',
            kind: 'chart',
            title: 'Trends & Variance Analysis',
            order: 2,
            locked: false,
            payload: {},
            rich_viz_specs: [
              {
                viz_id: 'rv_wf_q3',
                viz_type: 'waterfall',
                title: 'Q2 → Q3 Revenue Variance Bridge ($k)',
                data: [
                  { stage: 'Q2 Baseline', delta: 1880 },
                  { stage: 'Port Strike', delta: -520 },
                  { stage: 'Carrier Delay', delta: -140 },
                  { stage: 'Spot Reroute', delta: 200 },
                  { stage: 'Q3 Actual', delta: 1420 },
                ],
                encoding: { x: 'stage', y: 'delta' },
                backing_sql: 'SELECT stage, delta_usd_k AS delta FROM variance_bridge',
                snapshot_id: 'snap_2026_q3',
                source_ids: ['ds_1'],
              },
              {
                viz_id: 'rv_sk_flow',
                viz_type: 'sankey',
                title: 'Freight Volume Allocation Flow',
                data: [
                  { source: 'Origin Hub', target: 'Acme Logistics', value: 65 },
                  { source: 'Origin Hub', target: 'Harbor Freight', value: 25 },
                  { source: 'Origin Hub', target: 'Rail Intermodal', value: 10 },
                  { source: 'Acme Logistics', target: 'Delayed', value: 22 },
                  { source: 'Acme Logistics', target: 'On-Time', value: 43 },
                  { source: 'Harbor Freight', target: 'On-Time', value: 24 },
                  { source: 'Harbor Freight', target: 'Delayed', value: 1 },
                  { source: 'Rail Intermodal', target: 'On-Time', value: 10 },
                ],
                encoding: { source: 'source', target: 'target', value: 'value' },
                backing_sql: 'SELECT origin AS source, carrier AS target, shipments AS value FROM freight_flows',
                snapshot_id: 'snap_2026_q3',
                source_ids: ['ds_1'],
              },
              {
                viz_id: 'rv_hm_region',
                viz_type: 'heatmap',
                title: 'On-Time Delivery % (Region × Month)',
                data: [
                  { month: 'Jul', region: 'Northeast', rate: 72 },
                  { month: 'Aug', region: 'Northeast', rate: 64 },
                  { month: 'Sep', region: 'Northeast', rate: 84 },
                  { month: 'Jul', region: 'Midwest', rate: 95 },
                  { month: 'Aug', region: 'Midwest', rate: 94 },
                  { month: 'Sep', region: 'Midwest', rate: 96 },
                  { month: 'Jul', region: 'Southeast', rate: 91 },
                  { month: 'Aug', region: 'Southeast', rate: 92 },
                  { month: 'Sep', region: 'Southeast', rate: 93 },
                ],
                encoding: { x: 'month', y: 'region', value: 'rate' },
                backing_sql: 'SELECT month, region, on_time_pct AS rate FROM delivery_sla',
                snapshot_id: 'snap_2026_q3',
                source_ids: ['ds_1'],
              },
              {
                viz_id: 'rv_gantt',
                viz_type: 'timeline_gantt',
                title: 'Mitigation & Recovery Timeline',
                data: [
                  { task: 'Port Strike', start: '2026-07-08', end: '2026-08-22' },
                  { task: 'Carrier Audit', start: '2026-08-01', end: '2026-08-28' },
                  { task: 'Harbor Onboarding', start: '2026-08-20', end: '2026-09-20' },
                  { task: 'Route Cutover', start: '2026-09-15', end: '2026-10-15' },
                ],
                encoding: { task: 'task', start: 'start', end: 'end' },
                source_ids: ['doc_1'],
              },
            ],
            source_ids: ['ds_1', 'doc_1'],
            updated_in_version: 2,
          },
          {
            block_id: 'comparison_matrix',
            slot_id: 'comparison_and_entities',
            kind: 'comparison_matrix',
            title: 'Carriers & Connections',
            order: 3,
            locked: false,
            payload: {
              entities: ['Acme Logistics', 'Harbor Freight Co'],
              groups: [
                {
                  group: 'Reliability & Cost',
                  rows: [
                    { label: 'On-Time SLA', values: ['74%', '96%'], winner_idx: 1 },
                    { label: 'Avg Cost / Shipment', values: ['$410', '$435'], winner_idx: 0 },
                    { label: 'Port Redundancy', values: ['Single hub', '3 ports'], winner_idx: 1 },
                  ],
                },
              ],
            },
            rich_viz_specs: [
              {
                viz_id: 'rv_net_carriers',
                viz_type: 'network_graph',
                title: 'Carrier & Risk Connections Graph',
                data: [
                  { source: 'Northeast Sales', target: 'Acme Logistics', relation: 'PRIMARY_CARRIER' },
                  { source: 'Northeast Sales', target: 'Harbor Freight Co', relation: 'ALTERNATIVE_TO' },
                  { source: 'Acme Logistics', target: 'Dockworker Strike', relation: 'EXPOSED_TO' },
                  { source: 'Acme Logistics', target: 'Port Hub A', relation: 'SINGLE_POINT' },
                  { source: 'Harbor Freight Co', target: 'Port Hub B', relation: 'ROUTES_VIA' },
                  { source: 'Harbor Freight Co', target: 'Rail Intermodal', relation: 'BACKUP_LINK' },
                ],
                encoding: { source: 'source', target: 'target' },
                source_ids: ['ds_1', 'doc_1'],
              },
            ],
            source_ids: ['ds_1', 'doc_1'],
            updated_in_version: 2,
          },
        ],
      }),
    })
  })

  await page.reload()
  await expect(page.getByTestId('stage-mode-report')).toBeVisible()
  await page.getByTestId('stage-mode-report').click()
  await expect(page.getByTestId('rich-viz-card').first()).toBeVisible({ timeout: 15_000 })
  await page.getByRole('button', { name: 'Collapse analysis rail' }).click()
  await page.setViewportSize({ width: 1440, height: 1420 })
  await page.waitForTimeout(700)
  await page.locator('[data-testid="insight-stage"] > div').nth(1).evaluate((el) => { el.scrollTop = 260 })
  await page.waitForTimeout(600)
  await shot(page, 'report-rich-visuals.png')

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.getByTestId('report-outline-button').click()
  await expect(page.getByTestId('blueprint-drawer')).toBeVisible()
  await page.locator('[data-testid="blueprint-slot-visual_analysis"] details summary').click()
  await page.waitForTimeout(250)
  await shot(page, 'report-blueprint-drawer.png')
  await page.getByTestId('sheet-close').click()

  await page.getByTestId('report-diff-toggle').click()
  await expect(page.getByTestId('report-diff-view')).toBeVisible()
  await expect(page.getByTestId('diff-kpi-deltas')).toBeVisible()
  await page.waitForTimeout(250)
  await shot(page, 'report-diff-view.png')

  // v2.1 Phase 4: Export menu w/ Fact-Check Appendix toggle + Verify Claim Drawer
  await page.getByTestId('report-diff-toggle').click()
  await expect(page.getByTestId('report-export-button')).toBeVisible()
  await page.getByTestId('report-export-button').click()
  await expect(page.getByTestId('report-export-menu')).toBeVisible()
  await page.waitForTimeout(150)
  await shot(page, 'export-menu-appendix.png')
  await page.getByTestId('report-export-button').click()

  await page.route('**/v1/projects/*/report/blocks/*/provenance', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        block_id: 'kpi_strip',
        slot_id: 'key_metrics',
        title: 'Key Metrics',
        source_ids: ['ds_1', 'doc_1'],
        sql_queries: ['SELECT region, SUM(revenue)/1000 AS value FROM sample_sales GROUP BY region'],
        snapshots: [
          {
            dataset_id: 'ds_1',
            name: 'sample_sales',
            row_count: 180,
            snapshot_id: 'snap_2026_q3',
            blob_hash: 'a1b2c3d4e5f60718293a4b5c',
            columns: ['region', 'month', 'revenue'],
            sample_rows: [
              ['Northeast', '2026-07', 420000],
              ['Northeast', '2026-08', 380000],
              ['Midwest', '2026-07', 630000],
            ],
          },
        ],
        documents: [
          {
            doc_id: 'doc_1',
            title: 'Carrier Disruption Notice',
            ingested_at: '2026-12-29T14:20:00Z',
            content_hash: '9f8e7d6c5b4a3210',
            page_count: 3,
            excerpt: 'Dockworker strike suspended primary Northeast container unloading July 8–August 22.',
          },
        ],
        rich_viz_backing: [
          {
            viz_id: 'rv_kpi_bullet',
            title: 'Regional Revenue vs Target ($k)',
            viz_type: 'bullet',
            row_count: 4,
            snapshot_id: 'snap_2026_q3',
            backing_sql: 'SELECT region, SUM(revenue)/1000 AS value FROM sample_sales GROUP BY region',
          },
        ],
        passages: [],
        version_runs: [
          {
            run_id: 'run_demo_2',
            version: 2,
            prompt: 'Recompute Q3 totals after adding August port-delay dataset.',
            rows_analyzed: 180,
            total_rows: 180,
            sampled: false,
            uncertainty_flags: [],
          },
        ],
      }),
    }),
  )
  await page.locator('[data-testid="report-canvas"] button[data-testid^="verify-block-"]').first().click()
  await expect(page.getByTestId('verify-claim-drawer')).toBeVisible()
  await page.locator('[data-testid="verify-snapshots-section"] details summary').click()
  await page.waitForTimeout(200)
  await shot(page, 'verify-claim-drawer.png')
  await page.getByTestId('sheet-close').click()
  await page.unroute('**/v1/projects/*/report/blocks/*/provenance')
  await page.getByRole('button', { name: 'Expand analysis rail' }).click()

  await page.unroute('**/v1/projects/*/report/blueprint')
  await page.unroute('**/v1/projects/*/report/diffs*')
  await page.unroute('**/v1/projects/*/report/diff?*')
  await page.unroute('**/v1/projects/*/report/versions')
  await page.unroute('**/v1/projects/*/report')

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

test('v0.3 learning screenshot', async ({ page }, info) => {
  test.skip(info.project.name !== 'guide-v03', 'runs in the "guide-v03" project')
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
  await page.getByTestId('nav-tab-data').click()
  await page.getByTestId('data-tab-metrics').click()
  await page.getByRole('button', { name: 'Review System Learning' }).click()
  const drawer = page.getByTestId('learning-drawer')
  await expect(drawer.getByText('Verify disruptions against the carrier notice before exporting.')).toBeVisible()
  await shot(page, 'learning-drawer.png')
})
