// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { expect, test, vi } from 'vitest'

import { api } from '../api/client'
import { PlaybookBuilderModal } from './PlaybookBuilderModal'

test('guided playbook builder renders live SKILL.md preview and runs dry-run', async () => {
  const dryRunSpy = vi.spyOn(api, 'dryRunSkill').mockResolvedValue({
    ok: true,
    slug: 'vendor-audit',
    trust_tier: 'tier_a_declarative',
    estimated_tokens: 42,
    errors: [],
    warnings: [],
    rendered_skill_md: '---\nname: vendor-audit\n---\n',
    syntax_checked_in: 'none',
  })
  const authorSpy = vi.spyOn(api, 'authorSkill').mockResolvedValue({
    plugin: {
      plugin_id: 'vendor-audit',
      display_name: 'Vendor Audit',
      source_type: 'zip',
      source_uri: 'authored:vendor-audit',
      active_version: '1.0.0',
      active_sha256: 'a'.repeat(64),
      trust_tier: 'tier_a_declarative',
      status: 'active',
      scope: 'project',
      project_id: 'prj_default',
      manifest: {
        plugin_id: 'vendor-audit',
        display_name: 'Vendor Audit',
        version: '1.0.0',
        description: 'Audit suppliers.',
        source_type: 'zip',
        source_uri: null,
        trust_tier: 'tier_a_declarative',
        skills: [],
        commands: [],
        agents: [],
        has_scripts: false,
        has_hooks: false,
        has_mcp: false,
        raw_manifest: {},
      },
      approved_by: 'admin',
      approved_at: null,
      created_at: '2026-12-31T00:00:00Z',
      updated_at: '2026-12-31T00:00:00Z',
    },
    skills: [],
    bundle_uri: 's3://vernier/plugins/vendor-audit',
    rendered_skill_md: '---\nname: vendor-audit\n---\n',
    warnings: [],
  })

  const onCreated = vi.fn()
  const onClose = vi.fn()
  render(<PlaybookBuilderModal projectId="prj_default" onCreated={onCreated} onClose={onClose} />)

  fireEvent.change(screen.getByTestId('playbook-name-input'), { target: { value: 'Vendor Audit' } })
  fireEvent.change(screen.getByTestId('playbook-desc-input'), { target: { value: 'Audit suppliers.' } })
  expect(screen.getByTestId('playbook-skill-preview').textContent).toContain('name: vendor-audit')

  fireEvent.click(screen.getByTestId('playbook-test-button'))
  await waitFor(() => expect(screen.getByTestId('playbook-dryrun-result').textContent).toContain('Validation passed'))
  expect(dryRunSpy).toHaveBeenCalledTimes(1)

  fireEvent.click(screen.getByTestId('playbook-publish-button'))
  await waitFor(() => expect(authorSpy).toHaveBeenCalledTimes(1))
  expect(onCreated).toHaveBeenCalledTimes(1)

  dryRunSpy.mockRestore()
  authorSpy.mockRestore()
})
