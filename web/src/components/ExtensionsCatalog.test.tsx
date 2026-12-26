// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { ExtensionsCatalog } from './ExtensionsCatalog'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('renders 4 sections, toggles packs, creates custom pack, and tests MCP server', async () => {
  const packs = [
    {
      pack_id: 'general',
      name: 'General Intelligence',
      description: 'Broad multi-angle research.',
      trigger_keywords: [],
      default_facets: ['Overview', 'Competitors'],
      entity_types: ['Subject', 'Competitor'],
      relation_types: ['COMPETES_WITH'],
      suggested_transforms: [],
      enabled: true,
      is_builtin: true,
    },
  ]
  const fetchMock = vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path === '/v1/extensions' && (!init.method || init.method === 'GET')) {
      return Response.json({
        research_packs: packs,
        connectors: [
          {
            id: 'local_files',
            name: 'Local Files',
            description: 'Drop CSV or Parquet.',
            status: 'ready',
            status_label: 'Ready',
            config_hint: '',
          },
        ],
        mcp_servers: [],
        actions: [
          {
            id: 'workflows',
            name: 'n8n / Windmill Workflows',
            description: 'Signed webhooks.',
            configured: false,
            requires_approval: true,
            config_hint: 'Set WORKFLOW_WEBHOOK_URL.',
          },
        ],
      })
    }
    if (path === '/v1/auth/me') {
      return Response.json({
        user_id: 'owner',
        subject: 'owner',
        email: null,
        role: 'admin',
        groups: [],
        auth_mode: 'local',
        capabilities: ['packs:write', 'mcp:test', 'audit:read'],
      })
    }
    if (path === '/v1/extensions/packs/general' && init.method === 'PUT') {
      const body = JSON.parse(String(init.body)) as { enabled: boolean }
      return Response.json({ ...packs[0], enabled: body.enabled })
    }
    if (path === '/v1/extensions/packs' && init.method === 'POST') {
      return Response.json(
        {
          pack_id: 'climate_energy',
          name: 'Climate & Energy',
          description: 'Custom blueprint.',
          trigger_keywords: ['solar'],
          default_facets: ['Overview', 'Metrics'],
          entity_types: ['Subject', 'Metric'],
          relation_types: ['RELATED_TO'],
          suggested_transforms: [],
          enabled: true,
          is_builtin: false,
        },
        { status: 201 },
      )
    }
    if (path === '/v1/extensions/mcp/test' && init.method === 'POST') {
      return Response.json({
        ok: true,
        server: 'crm_readonly',
        tools: [
          { name: 'lookup_account', description: 'Read account', read_only: true, allowed: true },
        ],
        error: null,
      })
    }
    throw new Error(`Unexpected fetch: ${init.method} ${path}`)
  })
  vi.stubGlobal('fetch', fetchMock)

  render(<ExtensionsCatalog />)

  await screen.findByTestId('extensions-section-packs')
  expect(screen.getByTestId('extensions-section-connectors')).toBeTruthy()
  expect(screen.getByTestId('extensions-section-mcp')).toBeTruthy()
  expect(screen.getByTestId('extensions-section-actions')).toBeTruthy()
  expect(screen.getByText('Requires human approval before running')).toBeTruthy()

  // Toggle built-in pack off.
  const toggle = screen.getByLabelText('Enable General Intelligence') as HTMLInputElement
  expect(toggle.checked).toBe(true)
  fireEvent.click(toggle)
  await waitFor(() => expect(toggle.checked).toBe(false))

  // Create custom pack.
  fireEvent.click(screen.getByTestId('custom-pack-toggle'))
  fireEvent.change(screen.getByLabelText('Pack name'), { target: { value: 'Climate & Energy' } })
  fireEvent.change(screen.getByLabelText('Trigger keywords (comma-separated)'), {
    target: { value: 'solar' },
  })
  fireEvent.click(screen.getByRole('button', { name: 'Save pack' }))
  await screen.findByTestId('pack-card-climate_energy')

  // Test MCP discovery.
  await screen.findByTestId('mcp-test-form')
  fireEvent.change(screen.getByLabelText('MCP server name'), { target: { value: 'crm_readonly' } })
  fireEvent.change(screen.getByLabelText('MCP server URL'), {
    target: { value: 'http://127.0.0.1:8080/mcp' },
  })
  fireEvent.click(screen.getByRole('button', { name: 'Test & Discover Tools' }))
  await waitFor(() => expect(screen.getByTestId('mcp-test-result').textContent).toContain('lookup_account'))
})

it('shows read-only Admin lockout badges and hides MCP form for analysts', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () =>
      Response.json({
        research_packs: [
          {
            pack_id: 'general',
            name: 'General Intelligence',
            description: 'Broad research.',
            trigger_keywords: [],
            default_facets: ['Overview'],
            entity_types: ['Subject'],
            relation_types: ['RELATED_TO'],
            suggested_transforms: [],
            enabled: true,
            is_builtin: true,
          },
        ],
        connectors: [
          {
            id: 'dlt_connectors',
            name: 'dlt Connectors',
            description: 'External DB sync.',
            status: 'optional',
            status_label: 'Optional profile',
            config_hint: 'Secret env hint',
          },
        ],
        mcp_servers: [
          {
            name: 'crm',
            url: '',
            allowed_tools: [],
            discovered_tools: [],
            enabled: true,
          },
        ],
        actions: [
          {
            id: 'workflows',
            name: 'n8n / Windmill Workflows',
            description: 'Signed webhooks.',
            configured: false,
            requires_approval: true,
            config_hint: 'WORKFLOW_WEBHOOK_URL',
          },
        ],
      }),
    ),
  )

  render(
    <ExtensionsCatalog
      principal={{
        user_id: 'bob',
        subject: 'bob',
        email: 'bob@example.com',
        role: 'analyst',
        groups: ['analyst'],
        auth_mode: 'forward_auth',
        capabilities: ['intelligence:read', 'packs:write'],
      }}
    />,
  )

  await screen.findByTestId('extensions-section-connectors')
  expect(screen.queryByTestId('mcp-test-form')).toBeNull()
  expect(screen.queryByTestId('mcp-admin-lockout')).toBeNull()
  expect(screen.getByText('crm').parentElement?.textContent).toContain('Enabled by Admin')
  expect(screen.getAllByText('Contact Admin to enable').length).toBeGreaterThanOrEqual(2)
  expect(screen.queryByText('WORKFLOW_WEBHOOK_URL')).toBeNull()
  expect(screen.queryByText('Secret env hint')).toBeNull()
})
