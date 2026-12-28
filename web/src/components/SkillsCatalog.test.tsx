// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { SkillsCatalog } from './SkillsCatalog'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('renders built-in skills, reviews learned SKILL.md diff, and approves hot-reload', async () => {
  let approved = false
  const fetchMock = vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.startsWith('/v1/skills/catalog')) {
      return Response.json({
        builtin_skills: [
          {
            skill_id: 'pack:general',
            plugin_id: 'pack-general',
            name: 'general',
            description: 'Broad research blueprint.',
            version: '1.0.0',
            bundle_sha256: 'a'.repeat(64),
            allowed_tools: [],
            has_scripts: false,
            has_hooks: false,
            origin: 'builtin',
            status: 'active',
            scope: 'global',
            project_id: null,
            skill_md: '# General',
            resources: [],
          },
        ],
        installed_plugins: [
          {
            plugin_id: 'sql-recovery-sales-conversion',
            display_name: 'SQL Conversion Recovery (sales)',
            source_type: 'learned',
            source_uri: null,
            active_version: '1.0.0',
            active_sha256: 'b'.repeat(64),
            trust_tier: 'tier_a_declarative',
            status: approved ? 'active' : 'draft',
            scope: 'project',
            project_id: 'prj_default',
            manifest: {
              plugin_id: 'sql-recovery-sales-conversion',
              display_name: 'SQL Conversion Recovery (sales)',
              version: '1.0.0',
              description: 'Avoid recurring conversion SQL errors on sales.',
              source_type: 'learned',
              source_uri: null,
              trust_tier: 'tier_a_declarative',
              skills: ['sql-recovery-sales-conversion:sql-recovery-sales-conversion'],
              commands: [],
              agents: [],
              has_scripts: false,
              has_hooks: false,
              has_mcp: false,
              raw_manifest: { trigger: 'sql_recovery:conversion:sales' },
            },
            approved_by: approved ? 'owner' : null,
            approved_at: null,
            created_at: '2026-12-28T00:00:00Z',
            updated_at: '2026-12-28T00:00:00Z',
          },
        ],
        active_skills: [],
        draft_skills: [],
        commands: [],
      })
    }
    if (path.startsWith('/v1/plugins/installed/sql-recovery-sales-conversion/diff')) {
      return Response.json({
        plugin_id: 'sql-recovery-sales-conversion',
        skill_id: 'sql-recovery-sales-conversion:sql-recovery-sales-conversion',
        origin: 'learned',
        status: 'draft',
        base_md: '',
        proposed_md: 'Use TRY_CAST(col AS INT).',
        unified_diff: '+++ b/sql-recovery/SKILL.md\n+Use TRY_CAST(col AS INT).',
        trigger: 'sql_recovery:conversion:sales',
        evidence_run_ids: ['run_123'],
        versions: [],
      })
    }
    if (path === '/v1/plugins/sql-recovery-sales-conversion/approve' && init.method === 'POST') {
      approved = true
      return Response.json({ status: 'active' })
    }
    throw new Error(`Unexpected fetch: ${init.method} ${path}`)
  })
  vi.stubGlobal('fetch', fetchMock)

  render(
    <SkillsCatalog
      projectId="prj_default"
      principal={{
        user_id: 'owner',
        subject: 'owner',
        email: null,
        role: 'approver',
        groups: [],
        auth_mode: 'local',
        capabilities: ['research:run', 'intelligence:read'],
      }}
    />,
  )

  await screen.findByText('general')
  fireEvent.click(screen.getByTestId('skills-tab-drafts'))
  await screen.findByTestId('draft-plugin-sql-recovery-sales-conversion')

  fireEvent.click(screen.getByRole('button', { name: 'Review Diff' }))
  await waitFor(() =>
    expect(screen.getByTestId('skill-diff-sql-recovery-sales-conversion').textContent).toContain(
      'TRY_CAST',
    ),
  )

  fireEvent.click(screen.getByRole('button', { name: 'Approve & Hot-Reload' }))
  await waitFor(() =>
    expect(screen.queryByTestId('draft-plugin-sql-recovery-sales-conversion')).toBeNull(),
  )
})
