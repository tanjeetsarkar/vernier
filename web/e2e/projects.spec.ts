import { Buffer } from 'node:buffer'

import { expect, test, type Page } from '@playwright/test'

import type { AdaptationRecord, Playbook } from '../src/api/learningTypes.ts'

async function showData(page: Page) {
  const mobileTab = page.locator('[data-testid="nav-data"]:visible')
  if (await mobileTab.isVisible()) await mobileTab.click()
  else await page.getByTestId('nav-tab-data').click()
}

async function openSettings(page: Page) {
  if (!(await page.getByTestId('settings-menu').isVisible())) {
    await page.getByTestId('settings-menu-button').click()
  }
}

test('project selection isolates sources and retains a manual name and knowledge preference', async ({ page }) => {
  await page.goto('/')
  const select = page.getByTestId('project-select')
  const newProject = page.getByTestId('new-project')

  await newProject.click()
  await expect(select.locator('option:checked')).toHaveText('Untitled Project')
  const sourceProject = await select.inputValue()
  await showData(page)
  const dataHub = page.getByTestId('data-hub')
  await dataHub.getByTestId('upload-input').setInputFiles({
    name: 'metro_q3_service.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from('line,riders\nBlue,1900\nRed,2400\n'),
  })
  const datasetList = dataHub.getByTestId('dataset-list')
  await expect(datasetList).toContainText('metro_q3_service')
  await expect(select.locator('option:checked')).toHaveText('Metro Q3 Service')

  const otherDatasets = page.waitForResponse((response) => {
    const url = new URL(response.url())
    const scope = url.searchParams.get('project_id')
    return url.pathname === '/v1/datasets' && scope !== null && scope !== sourceProject
  })
  await newProject.click()
  await expect(select.locator('option:checked')).toHaveText('Untitled Project')
  const emptyProject = await select.inputValue()
  expect(await (await otherDatasets).json()).toEqual([])
  await showData(page)
  await expect(dataHub.getByText('metro_q3_service')).toHaveCount(0)
  await openSettings(page)
  await page.getByTestId('rename-project').click()
  await page.getByRole('textbox', { name: 'Project name' }).fill('Supply chain review')
  await page.getByRole('button', { name: 'Save name' }).click()
  await expect(select.locator('option:checked')).toHaveText('Supply chain review')
  const global = page.getByTestId('include-global-knowledge')
  await global.click()
  await expect(global).toBeChecked()

  await select.selectOption(sourceProject)
  await showData(page)
  await expect(datasetList).toContainText('metro_q3_service')
  await openSettings(page)
  await expect(global).not.toBeChecked()
  await select.selectOption(emptyProject)
  await expect(select.locator('option:checked')).toHaveText('Supply chain review')
  await openSettings(page)
  await expect(global).toBeChecked()
})

test('Learning stays within the viewport and starts a playbook in Workspace after activation', async ({ page }) => {
  const projectId = 'prj_default'
  const date = '2026-12-20T10:00:00Z'
  const longSource = `domain:${'official-registry-'.repeat(18)}example.org`
  let record: AdaptationRecord = {
    id: 'adp_registry', project_id: projectId, scope: 'project', kind: 'judgment_rule', status: 'pending_approval',
    summary: 'Verify the registry before exporting.', target_id: 'mem_registry', evidence_run_ids: [],
    before_json: {}, after_json: {}, created_at: date,
  }
  let playbook: Playbook = {
    id: 'plb_registry', project_id: projectId, name: 'Registry review', description: 'Compare filings.',
    trigger_pattern: 'Registry update', steps: [{ step_index: 1, plugin_name: 'doc_search', purpose: 'Find filings', param_template: {} }],
    source_run_id: null, status: 'draft', times_used: 0, created_at: date,
  }
  let startAttempts = 0
  await page.route('**/v1/**', async (route) => {
    const url = new URL(route.request().url())
    const path = `/v1/projects/${projectId}`
    const scope = url.searchParams.get('project_id')
    if (url.pathname === path) return route.fulfill({ json: { id: projectId, name: 'Default Workspace', status: 'active', goal_summary: 'Track registry changes.', include_global_knowledge: false } })
    if (url.pathname === `${path}/state`) return route.fulfill({ json: { project_id: projectId, active_thread_id: null, stage_mode: 'report', report: null, messages: [], ontology_node_count: 0 } })
    if (url.pathname === `${path}/adaptations`) return route.fulfill({ json: [record] })
    if (url.pathname === `${path}/learning/sources`) return route.fulfill({ json: [{
      source_key: longSource, entity_type: 'Organization', total_calls: 10, success_calls: 8, blocked_calls: 1,
      cited_in_decisions: 1, avg_latency_ms: 5, reliability_score: 0.87, updated_at: date,
    }] })
    if (url.pathname === `${path}/playbooks`) return route.fulfill({ json: [playbook] })
    if (url.pathname === '/v1/adaptations/adp_registry/approve' && scope === projectId) {
      expect(route.request().postDataJSON()).toEqual({ promote_global: true })
      record = { ...record, status: 'active', scope: 'global' }
      return route.fulfill({ json: record })
    }
    if (url.pathname === '/v1/adaptations/adp_registry/rollback' && scope === projectId) {
      record = { ...record, status: 'rolled_back' }
      return route.fulfill({ json: record })
    }
    if (url.pathname === '/v1/playbooks/plb_registry/activate' && scope === projectId) {
      playbook = { ...playbook, status: 'active' }
      return route.fulfill({ json: playbook })
    }
    if (url.pathname === '/v1/threads' && route.request().method() === 'POST') {
      expect(route.request().postDataJSON()).toEqual({ title: 'Registry review', project_id: projectId })
      return route.fulfill({ json: { id: 'thr_registry', project_id: projectId } })
    }
    if (url.pathname === '/v1/playbooks/plb_registry/run' && scope === projectId) {
      expect(route.request().postDataJSON()).toEqual({ thread_id: 'thr_registry' })
      if (startAttempts++ === 0) return route.fulfill({ status: 409, json: { detail: 'Try again after refreshing.' } })
      return route.fulfill({ json: { id: 'run_registry', prompt: 'Follow the registry playbook' } })
    }
    if (url.pathname === '/v1/runs/run_registry/stream' && scope === projectId) {
      const event = { seq: 1, event_type: 'run_completed', payload: { final_answer: 'Registry filings compared.' } }
      return route.fulfill({ contentType: 'text/event-stream', body: `data: ${JSON.stringify(event)}\n\n` })
    }
    return route.fallback()
  })

  await page.goto('/')
  const desktopData = page.getByTestId('nav-tab-data')
  if (await desktopData.isVisible()) await desktopData.click()
  else await page.getByTestId('nav-data').click()
  await page.getByTestId('data-tab-metrics').click()
  await page.getByRole('button', { name: 'Review System Learning' }).click()
  const drawer = page.getByTestId('learning-drawer')
  await expect(drawer.getByText('Track registry changes.')).toBeVisible()
  await expect(drawer.getByText('87%')).toBeVisible()
  await expect(drawer.getByText(longSource)).toBeVisible()
  expect(await drawer.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBeTruthy()
  await expect(drawer.getByRole('button', { name: 'Run playbook' })).toHaveCount(0)
  await drawer.getByRole('button', { name: 'Promote to Global' }).click()
  await expect(drawer.getByText('Judgment rule · Global', { exact: true })).toBeVisible()
  await drawer.getByRole('button', { name: 'Rollback' }).click()
  await expect(drawer.getByText('Judgment rule · Global · Rolled back')).toBeVisible()

  await drawer.getByRole('button', { name: 'Activate' }).click()
  const run = drawer.getByRole('button', { name: 'Run playbook' })
  await run.click()
  await expect(drawer.getByRole('alert')).toContainText('Try again after refreshing.')
  await run.click()
  await expect(drawer).toHaveCount(0)
  const mobileHandle = page.getByTestId('mobile-rail-handle')
  if (await mobileHandle.isVisible()) await mobileHandle.click()
  await expect(page.getByTestId('run-card').getByTestId('final-answer')).toContainText('Registry filings compared.')
})
