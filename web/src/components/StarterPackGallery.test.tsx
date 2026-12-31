// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { expect, test, vi } from 'vitest'

import { api } from '../api/client'
import { StarterPackGallery } from './StarterPackGallery'

test('starter pack gallery shows self-hosted setup card and enforces viewer lockout', async () => {
  const packsSpy = vi.spyOn(api, 'starterPacks').mockResolvedValue([
    {
      pack_id: 'procurement_dossier',
      name: 'Public Procurement & Investigative Dossier',
      tagline: 'Spot threshold-splitting.',
      description: 'Sample municipal contracts.',
      persona: 'Journalists & OSINT',
      sample_files: ['municipal_contracts_2024_2025.csv'],
      playbook_names: ['shell-company-audit'],
      slot_count: 5,
      suggested_prompts: [],
    },
  ])
  const launchSpy = vi.spyOn(api, 'launchStarterPack').mockResolvedValue({
    project_id: 'prj_demo',
    project_name: 'Demo',
    pack_id: 'procurement_dossier',
    report_id: 'rpt_demo',
    dataset_ids: ['ds_1'],
    document_ids: ['doc_1'],
    playbook_ids: ['pb_1', 'pb_2'],
    suggested_prompts: [],
    elapsed_ms: 420,
  })

  // Self-hosted admin with no LLM key sees setup banner + enabled Launch
  const { unmount } = render(
    <StarterPackGallery
      status={{
        settings: { web_search_enabled: false },
        web_search_configured: false,
        web_search_provider: 'none',
        web_search_effective: false,
        llm_provider: 'openrouter',
        llm_model: 'openrouter/free',
        mcp_enabled: false,
        deployment_mode: 'self_hosted',
        llm_configured: false,
      }}
      principal={{ user_id: 'admin', subject: 'admin', email: 'admin@example.com', role: 'admin', groups: [], auth_mode: 'local', capabilities: [] }}
      onLaunched={vi.fn()}
    />,
  )
  await waitFor(() => expect(screen.getByTestId('starter-pack-card-procurement_dossier')).toBeTruthy())
  expect(screen.getByTestId('self-hosted-setup-banner')).toBeTruthy()
  fireEvent.click(screen.getByTestId('launch-starter-procurement_dossier'))
  await waitFor(() => expect(launchSpy).toHaveBeenCalledWith('procurement_dossier'))
  unmount()

  // Hosted viewer sees NO setup banner and disabled Launch button
  render(
    <StarterPackGallery
      status={{
        settings: { web_search_enabled: false },
        web_search_configured: false,
        web_search_provider: 'none',
        web_search_effective: false,
        llm_provider: 'openrouter',
        llm_model: 'openrouter/free',
        mcp_enabled: false,
        deployment_mode: 'hosted',
        llm_configured: false,
      }}
      principal={{ user_id: 'reader', subject: 'reader', email: 'reader@example.com', role: 'viewer', groups: [], auth_mode: 'local', capabilities: [] }}
    />,
  )
  await waitFor(() => expect(screen.getByTestId('launch-starter-procurement_dossier')).toBeTruthy())
  expect(screen.queryByTestId('self-hosted-setup-banner')).toBeNull()
  expect((screen.getByTestId('launch-starter-procurement_dossier') as HTMLButtonElement).disabled).toBe(true)

  packsSpy.mockRestore()
  launchSpy.mockRestore()
})
