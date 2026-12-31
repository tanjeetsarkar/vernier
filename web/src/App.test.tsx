// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import App from './App'
import type { AdaptationRecord, Playbook } from './api/learningTypes'
import { DEFAULT_PROJECT_ID, type ProjectSummary } from './api/types'
import { SheetProvider } from './components/BottomSheet'
import { clearWorkspaceSessionCache } from './lib/workspaceSession'

const first = DEFAULT_PROJECT_ID
const second = 'prj_market'
const date = '2026-12-20T10:00:00Z'
const project = (id: string, name: string): ProjectSummary => ({
  id, name, name_source: 'default', name_locked: false, goal_summary: '', domain_tags: [],
  include_global_knowledge: false, status: 'active', created_at: date, updated_at: date,
  source_count: 0, run_count: 0, decision_count: 0,
})

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => { resolve = done })
  return { promise, resolve }
}

type Route = (url: URL, request: RequestInit) => Response | Promise<Response> | undefined

function renderWorkbench(projects: ProjectSummary[], route: Route) {
  const fetch = vi.fn(async (path: string, request: RequestInit = {}) => {
    const url = new URL(path, 'http://localhost')
    const response = route(url, request)
    if (response) return response
    if (url.pathname === '/v1/projects' && url.searchParams.get('status') === 'active') return Response.json(projects)
    if (url.pathname === '/v1/workspace') return Response.json({ settings: { web_search_enabled: false } })
    if (url.pathname === '/v1/approvals') return Response.json([])
    if (url.pathname === '/v1/pipelines/runs') return Response.json([])
    if (url.pathname === '/v1/pipelines/dlq') return Response.json([])
    if (url.pathname === '/v1/plugins') return Response.json([])
    if (url.pathname === '/v1/watches') return Response.json([])
    if (url.pathname === '/v1/semantic') return Response.json([])
    if (url.pathname === '/v1/extensions') {
      return Response.json({ research_packs: [], connectors: [], mcp_servers: [], actions: [] })
    }
    if (url.pathname === '/v1/auth/me') {
      return Response.json({
        user_id: 'owner',
        subject: 'owner',
        email: null,
        role: 'admin',
        groups: [],
        auth_mode: 'local',
        capabilities: ['intelligence:read', 'report:export', 'research:run', 'data:write', 'packs:write', 'approvals:decide', 'mcp:test', 'audit:read', 'usage:read_all'],
      })
    }
    if (/^\/v1\/projects\/[^/]+\/usage$/.test(url.pathname)) {
      const pid = url.pathname.split('/')[3]
      return Response.json({
        project_id: pid,
        month: '2026-12',
        tokens_used: 0,
        monthly_token_budget: 2_000_000,
        percent_used: 0,
        warn_at_percent: 80,
        warn: false,
        exceeded: false,
      })
    }
    if (/^\/v1\/projects\/[^/]+\/state$/.test(url.pathname)) {
      const pid = url.pathname.split('/')[3]
      const body = request.method === 'PATCH' && request.body ? JSON.parse(String(request.body)) as { stage_mode?: string; active_thread_id?: string | null } : {}
      return Response.json({
        project_id: pid,
        active_thread_id: body.active_thread_id ?? null,
        stage_mode: body.stage_mode ?? 'report',
        report: null,
        messages: [],
        ontology_node_count: 0,
      })
    }
    if (/^\/v1\/projects\/[^/]+\/report$/.test(url.pathname)) {
      return Response.json({ detail: 'no living report' }, { status: 404 })
    }
    if (/^\/v1\/projects\/[^/]+\/report\/versions$/.test(url.pathname)) return Response.json([])
    if (/^\/v1\/projects\/[^/]+\/ontology$/.test(url.pathname)) {
      return Response.json({
        project_id: first,
        focal_node_id: null,
        nodes: [],
        edges: [],
        total_nodes: 0,
        showing_count: 0,
        cross_project_links: [],
      })
    }
    if (url.searchParams.has('project_id')) {
      if (url.pathname === '/v1/datasets' || url.pathname === '/v1/documents') return Response.json([])
      if (url.pathname === '/v1/workspace/starter-state') return Response.json({ digests: [], starter_questions: [] })
    }
    throw new Error(`Unexpected request: ${request.method} ${path}`)
  })
  vi.stubGlobal('fetch', fetch)
  render(<SheetProvider><App /></SheetProvider>)
  return fetch
}

const openSettingsMenu = () => {
  if (!screen.queryByTestId('settings-menu')) {
    fireEvent.click(screen.getByTestId('settings-menu-button'))
  }
}
const selection = () => screen.getByRole<HTMLSelectElement>('combobox', { name: 'Project' })
const prompt = () => screen.getByTestId<HTMLTextAreaElement>('prompt-input')
const knowledge = () => {
  openSettingsMenu()
  return screen.getByTestId<HTMLInputElement>('include-global-knowledge')
}
const ask = (text: string) => {
  fireEvent.change(prompt(), { target: { value: text } })
  fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
}

afterEach(() => {
  cleanup()
  clearWorkspaceSessionCache()
  vi.unstubAllGlobals()
})

it('exposes strictly 3 primary navigation destinations', async () => {
  renderWorkbench([project(first, 'Default Workspace')], () => undefined)
  const nav = screen.getByTestId('primary-nav')
  expect(within(nav).getAllByRole('button').map((b) => b.textContent)).toEqual([
    'Workspace',
    'Evidence & Data',
    'Monitors & Queue',
  ])
  const mobileNav = screen.getByTestId('mobile-nav')
  expect(within(mobileNav).getAllByRole('button').map((b) => b.textContent)).toEqual([
    'Workspace',
    'Evidence',
    'Queue',
  ])
})

it('hides admin controls, API key, and LLM model details from non-admins and shows budget pill', async () => {
  renderWorkbench([project(first, 'Default Workspace')], (url) => {
    if (url.pathname === '/v1/auth/me') {
      return Response.json({
        user_id: 'bob',
        subject: 'bob',
        email: 'bob@example.com',
        role: 'analyst',
        groups: ['analyst'],
        auth_mode: 'forward_auth',
        capabilities: ['intelligence:read', 'report:export', 'research:run', 'data:write', 'packs:write'],
      })
    }
    if (url.pathname === `/v1/projects/${first}/usage`) {
      return Response.json({
        project_id: first,
        month: '2026-12',
        tokens_used: 900_000,
        monthly_token_budget: 1_000_000,
        percent_used: 90,
        warn_at_percent: 80,
        warn: true,
        exceeded: false,
      })
    }
    return undefined
  })

  await screen.findByTestId('budget-warning-pill')
  openSettingsMenu()
  await screen.findByTestId('user-role-badge')
  expect(screen.queryByTestId('settings-admin-section')).toBeNull()
  expect(screen.queryByTestId('admin-model-info')).toBeNull()
  expect(screen.queryByLabelText('API key (optional)')).toBeNull()
  expect(screen.getByTestId('web-policy-readonly')).toBeTruthy()
})

it('creates and selects a project without a dialog, then renames it inline and changes its knowledge setting', async () => {
  const id = 'prj_new'
  const projects = [project(first, 'Default Workspace')]
  const fetch = renderWorkbench(projects, (url, request) => {
    if (url.pathname === '/v1/projects' && request.method === 'POST') {
      projects.push(project(id, 'Untitled Project'))
      return Response.json(projects[1], { status: 201 })
    }
    if (url.pathname === `/v1/projects/${id}` && request.method === 'PATCH') {
      const patch = JSON.parse(String(request.body)) as Partial<ProjectSummary>
      projects[1] = { ...projects[1], ...patch }
      return Response.json(projects[1])
    }
  })

  expect(selection().value).toBe(first)
  fireEvent.click(screen.getByTestId('new-project'))
  await screen.findByRole('option', { name: 'Untitled Project' })
  expect(selection().value).toBe(id)
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(fetch).toHaveBeenCalledWith('/v1/projects', expect.objectContaining({ method: 'POST', body: '{}' }))

  openSettingsMenu()
  fireEvent.click(screen.getByTestId('rename-project'))
  fireEvent.change(screen.getByRole('textbox', { name: 'Project name' }), { target: { value: 'Market Brief' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save name' }))
  await screen.findByRole('option', { name: 'Market Brief' })
  expect(screen.queryByRole('textbox', { name: 'Project name' })).toBeNull()

  fireEvent.click(knowledge())
  await waitFor(() => expect(knowledge().disabled).toBe(false))
  fireEvent.change(selection(), { target: { value: first } })
  expect(knowledge().checked).toBe(false)
  fireEvent.change(selection(), { target: { value: id } })
  expect(knowledge().checked).toBe(true)
})

it('reverts a failed knowledge setting in its original project without showing the error in another', async () => {
  const save = deferred<Response>()
  renderWorkbench([project(first, 'Default Workspace'), project(second, 'Market')], (url, request) => {
    if (url.pathname === `/v1/projects/${first}` && request.method === 'PATCH') return save.promise
  })
  await screen.findByRole('option', { name: 'Market' })
  fireEvent.click(knowledge())
  expect(knowledge().checked).toBe(true)
  expect(knowledge().disabled).toBe(true)

  fireEvent.change(selection(), { target: { value: second } })
  expect(knowledge().checked).toBe(false)
  await act(async () => save.resolve(Response.json({ detail: 'Could not update project' }, { status: 409 })))
  expect(screen.queryByRole('alert')).toBeNull()

  fireEvent.change(selection(), { target: { value: first } })
  expect(knowledge().checked).toBe(false)
  expect(screen.getAllByRole('alert').some((el) => el.textContent?.includes('Could not update project'))).toBe(true)
})

it('does not replace a manual selection with a project created in the background', async () => {
  const projects = [project(first, 'Default Workspace'), project(second, 'Market')]
  const creation = deferred<Response>()
  renderWorkbench(projects, (url, request) => {
    if (url.pathname === '/v1/projects' && request.method === 'POST') return creation.promise
  })
  await screen.findByRole('option', { name: 'Market' })
  fireEvent.click(screen.getByTestId('new-project'))
  fireEvent.change(selection(), { target: { value: second } })
  projects.push(project('prj_late', 'Untitled Project'))
  await act(async () => creation.resolve(Response.json(projects[2], { status: 201 })))
  await screen.findByRole('option', { name: 'Untitled Project' })
  expect(selection().value).toBe(second)
})

it('keeps late source data and accepted/live runs in their original project while refreshing names', async () => {
  const projects = [project(first, 'Default Workspace'), project(second, 'Market')]
  const sources = deferred<{ id: string; title: string; source_plugin: string; source_uri: string; ingested_at: string; published_at: null }[]>()
  const starting = deferred<Response>()
  let stream: ReadableStreamDefaultController<Uint8Array> | undefined
  const fetch = renderWorkbench(projects, (url, request) => {
    const scope = url.searchParams.get('project_id')
    if (url.pathname === '/v1/documents' && scope === first) return sources.promise.then((docs) => Response.json(docs))
    if (url.pathname === '/v1/documents' && scope === second) {
      return Response.json([{ id: 'doc_market', title: 'Market source', source_plugin: 'web_url', source_uri: 'https://example.com', ingested_at: date, published_at: null }])
    }
    if (url.pathname === '/v1/threads' && JSON.parse(String(request.body)).project_id === first) {
      return Response.json({ id: 'thread_first', project_id: first })
    }
    if (url.pathname === '/v1/threads/thread_first/runs' && scope === first) {
      return JSON.parse(String(request.body)).prompt === 'First project question'
        ? starting.promise
        : Response.json({ id: 'run_followup', project_id: first })
    }
    if (url.pathname === '/v1/runs/run_first/stream' && scope === first) {
      return new Response(new ReadableStream<Uint8Array>({
        start(controller) { stream = controller },
      }))
    }
    if (url.pathname === '/v1/runs/run_followup/stream' && scope === first) {
      return new Response(`data: ${JSON.stringify({ seq: 1, event_type: 'run_completed', payload: {} })}\n\n`)
    }
  })
  const runPath = `/v1/threads/thread_first/runs?project_id=${first}`
  await screen.findByRole('option', { name: 'Market' })
  await screen.findByTestId('prompt-input')
  ask('First project question')
  await waitFor(() => expect(fetch).toHaveBeenCalledWith(runPath, expect.objectContaining({ method: 'POST' })))

  fireEvent.change(selection(), { target: { value: second } })
  fireEvent.click(screen.getByTestId('nav-tab-data'))
  await screen.findByText(/Market source/)
  fireEvent.click(screen.getByTestId('nav-tab-workspace'))
  fireEvent.change(prompt(), { target: { value: 'Market draft' } })
  projects[0].name = 'Derived Project Name'
  await act(async () => {
    sources.resolve([{ id: 'doc_first', title: 'Private first source', source_plugin: 'web_url', source_uri: 'https://example.com', ingested_at: date, published_at: null }])
    starting.resolve(Response.json({ id: 'run_first', project_id: first }))
  })
  await screen.findByRole('option', { name: 'Derived Project Name' })
  await waitFor(() => expect(stream).toBeDefined())
  expect(selection().value).toBe(second)
  expect(screen.queryByText(/Private first source/)).toBeNull()
  expect(screen.queryByTestId('run-card')).toBeNull()

  projects[0].name = 'Refined Project Name'
  await act(async () => {
    const data = { seq: 1, event_type: 'run_completed', payload: { final_answer: 'Private first answer' } }
    stream?.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(data)}\n\n`))
    stream?.close()
  })
  await screen.findByRole('option', { name: 'Refined Project Name' })
  expect(screen.queryByText('Private first answer')).toBeNull()
  expect(prompt().value).toBe('Market draft')

  fireEvent.change(selection(), { target: { value: first } })
  await screen.findByText('Private first answer')
  ask('Follow up in first project')
  await screen.findByText('Follow up in first project')
  fireEvent.click(screen.getByTestId('nav-tab-data'))
  await screen.findByText(/Private first source/)
  expect(screen.queryByText(/Market source/)).toBeNull()
  expect(fetch.mock.calls.filter(([path]) => path === '/v1/threads')).toHaveLength(1)
  expect(fetch.mock.calls.filter(([path]) => path === runPath)).toHaveLength(2)
})

it('keeps shared learning read-only and attaches a late playbook run to its original project thread', async () => {
  const projects = [
    project(first, 'Default Workspace'),
    { ...project(second, 'Market'), include_global_knowledge: true },
  ]
  const record: AdaptationRecord = {
    id: 'adp_shared', project_id: first, scope: 'global', kind: 'judgment_rule', summary: 'Verify official sources',
    target_id: 'mem_shared', before_json: {}, after_json: {}, evidence_run_ids: ['run_private'], status: 'active', created_at: date,
  }
  const playbook: Playbook = {
    id: 'plb_registry', project_id: first, name: 'Registry review', description: '', trigger_pattern: '', steps: [],
    source_run_id: null, status: 'active', times_used: 0, created_at: date,
  }
  const starting = deferred<Response>()
  const fetch = renderWorkbench(projects, (url) => {
    const scope = url.searchParams.get('project_id')
    for (const p of projects) {
      const path = `/v1/projects/${p.id}`
      if (url.pathname === path) return Response.json(p)
      if (url.pathname === `${path}/adaptations`) {
        return Response.json([p.id === first ? record : { ...record, project_id: 'global', evidence_run_ids: [] }])
      }
      if (url.pathname === `${path}/learning/sources`) return Response.json([])
      if (url.pathname === `${path}/playbooks`) return Response.json(p.id === first ? [playbook] : [])
    }
    if (url.pathname === '/v1/threads') return Response.json({ id: 'thread_registry', project_id: first })
    if (url.pathname === '/v1/playbooks/plb_registry/run' && scope === first) return starting.promise
    if (url.pathname === '/v1/threads/thread_registry/runs' && scope === first) {
      return Response.json({ id: 'run_asked', project_id: first })
    }
    if (url.pathname.startsWith('/v1/runs/') && url.pathname.endsWith('/stream') && scope === first) {
      const answer = url.pathname.includes('run_registry') ? 'Registry results' : 'Follow-up answer'
      return new Response(`data: ${JSON.stringify({ seq: 1, event_type: 'run_completed', payload: { final_answer: answer } })}\n\n`)
    }
  })
  await screen.findByRole('option', { name: 'Market' })
  fireEvent.click(screen.getByTestId('nav-tab-data'))
  fireEvent.click(screen.getByTestId('data-tab-metrics'))
  fireEvent.click(screen.getByRole('button', { name: 'Review System Learning' }))
  await screen.findByText('Verify official sources')
  expect(screen.getByRole('button', { name: 'Rollback' })).toBeTruthy()
  expect(screen.getByText('Evidence runs')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Run playbook' }))
  await waitFor(() => expect(fetch).toHaveBeenCalledWith(
    `/v1/playbooks/plb_registry/run?project_id=${first}`,
    expect.objectContaining({ method: 'POST', body: '{"thread_id":"thread_registry"}' }),
  ))

  fireEvent.click(screen.getByRole('button', { name: 'Close' }))
  fireEvent.change(selection(), { target: { value: second } })
  fireEvent.click(screen.getByTestId('data-tab-metrics'))
  fireEvent.click(screen.getByRole('button', { name: 'Review System Learning' }))
  await screen.findByText('Judgment rule · Global (read-only)')
  expect(screen.queryByRole('button', { name: 'Rollback' })).toBeNull()
  expect(screen.queryByText('Evidence runs')).toBeNull()
  expect(screen.queryByText('Registry review')).toBeNull()
  await act(async () => starting.resolve(Response.json({ id: 'run_registry', prompt: 'Follow the registry playbook' })))
  expect(screen.getByTestId('learning-drawer')).toBeTruthy()
  expect(screen.queryByText('Registry results')).toBeNull()

  fireEvent.click(screen.getByRole('button', { name: 'Close' }))
  fireEvent.change(selection(), { target: { value: first } })
  await screen.findByText('Registry results')
  ask('Did any sources disagree?')
  await screen.findByText('Follow-up answer')
  expect(fetch.mock.calls.filter(([path]) => path === '/v1/threads')).toHaveLength(1)
})

it('can draft a playbook from a completed non-SQL investigation without using query endorsement', async () => {
  const fetch = renderWorkbench([project(first, 'Default Workspace')], (url) => {
    const scope = url.searchParams.get('project_id')
    if (url.pathname === '/v1/threads') return Response.json({ id: 'thread_research' })
    if (url.pathname === '/v1/threads/thread_research/runs' && scope === first) return Response.json({ id: 'run_research' })
    if (url.pathname === '/v1/runs/run_research/stream' && scope === first) {
      const frames = ['list_sources', 'doc_search', 'list_sources'].flatMap((tool, i) => [
        { event_type: 'step_started', payload: { step_id: `${i}`, kind: 'tool', label: tool } },
        { event_type: 'tool_call', payload: { step_id: `${i}`, tool } },
        { event_type: 'step_completed', payload: { step_id: `${i}`, status: 'ok' } },
      ])
      const events = [...frames, { event_type: 'run_completed', payload: { final_answer: 'Research complete' } }]
      return new Response(events.map((event, index) => `data: ${JSON.stringify({ ...event, seq: index + 1 })}\n\n`).join(''))
    }
    if (url.pathname === '/v1/runs/run_research/endorse' && scope === first) {
      return Response.json({ name: 'Research workflow' })
    }
  })
  await screen.findByTestId('prompt-input')
  ask('Summarize current evidence')
  fireEvent.click(await screen.findByTestId('draft-playbook'))
  expect(screen.queryByTestId('endorse-query')).toBeNull()
  await screen.findByText('Drafted “Research workflow”. Activate it in System Learning.')
  expect(fetch).toHaveBeenCalledWith(
    `/v1/runs/run_research/endorse?project_id=${first}`,
    expect.objectContaining({ method: 'POST', body: '{"playbook_only":true}' }),
  )
})

it('restores hydrated session state across project and tab switches without flashing AskSurface', async () => {
  const projects = [project(first, 'Project A'), project(second, 'Project B')]
  const reportA = {
    report_id: 'rpt_a',
    project_id: first,
    title: 'Report A',
    subject: 'Alpha',
    pack_id: 'general',
    version: 2,
    covered_facets: [],
    updated_at: date,
    blocks: [
      {
        block_id: 'exec_summary',
        kind: 'executive_summary',
        title: 'Executive Summary',
        order: 0,
        payload: { markdown: 'Alpha intelligence summary.' },
        source_ids: [],
        updated_in_version: 2,
      },
    ],
  }
  const patched: string[] = []
  renderWorkbench(projects, (url, request) => {
    if (url.pathname === `/v1/projects/${first}/state`) {
      if (request.method === 'PATCH') {
        patched.push(String(request.body))
      }
      return Response.json({
        project_id: first,
        active_thread_id: 'thr_a',
        stage_mode: 'report',
        report: reportA,
        messages: [
          {
            run_id: 'run_a',
            thread_id: 'thr_a',
            prompt: 'Analyze Alpha',
            status: 'completed',
            final_answer: 'Alpha answer',
            error: null,
            created_at: date,
            updated_at: date,
          },
        ],
        ontology_node_count: 3,
      })
    }
    if (url.pathname === `/v1/projects/${first}/report`) return Response.json(reportA)
    if (url.pathname === '/v1/runs/run_a/stream') {
      return new Response(
        `data: ${JSON.stringify({ seq: 1, event_type: 'run_completed', payload: { final_answer: 'Alpha answer' } })}\n\n`,
      )
    }
  })

  await screen.findByText('Alpha intelligence summary.')
  expect(screen.queryByTestId('ask-surface')).toBeNull()

  // Switch stage mode to data -> persists via PATCH and survives Workspace -> Data -> Actions -> Workspace.
  fireEvent.click(screen.getByTestId('stage-mode-data'))
  await waitFor(() => expect(patched).toContain('{"stage_mode":"data"}'))
  fireEvent.click(screen.getByTestId('nav-tab-data'))
  fireEvent.click(screen.getByTestId('nav-tab-actions'))
  fireEvent.click(screen.getByTestId('nav-tab-workspace'))
  expect(screen.getByTestId('stage-mode-data').getAttribute('aria-selected')).toBe('true')

  // Switch to empty Project B (shows AskSurface), then back to Project A (restores data tab + report).
  fireEvent.change(selection(), { target: { value: second } })
  await screen.findByTestId('prompt-input')
  fireEvent.change(selection(), { target: { value: first } })
  expect(screen.getByTestId('stage-mode-data').getAttribute('aria-selected')).toBe('true')
  fireEvent.click(screen.getByTestId('stage-mode-report'))
  expect(screen.getByText('Alpha intelligence summary.')).toBeTruthy()

  // Clicking + New Research opens AskSurface without losing backend data.
  fireEvent.click(screen.getByTestId('new-research-button'))
  expect(screen.getByTestId('ask-surface')).toBeTruthy()
  expect(screen.getByTestId('prompt-input')).toBeTruthy()
})
