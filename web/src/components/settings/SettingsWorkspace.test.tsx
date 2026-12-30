// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { AuthMe } from '../../api/types'
import { AskSurface } from '../AskSurface'
import { SettingsWorkspace } from './SettingsWorkspace'

vi.mock('../../api/client', () => ({
  ApiError: class ApiError extends Error {
    status: number
    constructor(status: number, message: string) {
      super(message)
      this.status = status
    }
  },
  api: {
    mySettings: vi.fn(),
    updateMySettings: vi.fn(),
    availableModels: vi.fn(),
    adminLimits: vi.fn(),
    updateAdminLimits: vi.fn(),
    adminProviders: vi.fn(),
    createAdminProvider: vi.fn(),
    updateAdminProvider: vi.fn(),
    deleteAdminProvider: vi.fn(),
    testAdminProvider: vi.fn(),
    adminUsers: vi.fn(),
    createAdminUser: vi.fn(),
    updateAdminUser: vi.fn(),
    adminUsage: vi.fn(),
    adminAudit: vi.fn(),
    starterState: vi.fn(),
  },
}))

import { api } from '../../api/client'

const viewer: AuthMe = {
  user_id: 'usr_v1',
  subject: 'usr_v1',
  email: 'viewer@vernier.local',
  role: 'viewer',
  groups: [],
  auth_mode: 'local',
  capabilities: [],
}

const admin: AuthMe = { ...viewer, user_id: 'usr_a1', subject: 'usr_a1', email: 'admin@vernier.local', role: 'admin' }

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.mySettings).mockResolvedValue({
    user_id: 'usr_v1',
    email: 'viewer@vernier.local',
    role: 'viewer',
    preferences: {
      theme: 'system',
      default_model_id: null,
      default_export_format: 'pdf',
      include_fact_check_appendix: true,
      notifications_enabled: true,
    },
    default_model_id: null,
    user_memory: 'Prefer concise summaries.',
    user_memory_char_limit: 1375,
    budget: {
      user_id: 'usr_v1',
      month: '2026-12',
      tokens_used: 12000,
      monthly_token_limit: 100000,
      token_percent_used: 12,
      usd_used: 0.4,
      monthly_usd_limit: 10,
      usd_percent_used: 4,
      warn_at_percent: 80,
      warn: false,
      exceeded: false,
      exceeded_reason: null,
    },
  })
  vi.mocked(api.availableModels).mockResolvedValue([
    {
      model_id: 'anthropic/claude-sonnet-4',
      provider_id: 'openrouter',
      display_name: 'Claude Sonnet 4',
      tier: 'deep_research',
      context_window: 200000,
      input_cost_per_1m_usd: 3,
      output_cost_per_1m_usd: 15,
      user_selectable: true,
      supports_vision: true,
    },
  ])
  vi.mocked(api.adminLimits).mockResolvedValue({
    max_steps: 25,
    max_tool_calls: 40,
    max_tokens_per_run: 120000,
    wall_clock_seconds: 600,
    llm_timeout_seconds: 120,
    sandbox_timeout_seconds: 60,
    max_report_slots: 10,
    default_org_monthly_tokens: 10000000,
    default_user_monthly_tokens: 1000000,
    default_user_monthly_usd: 25,
    warn_at_percent: 80,
    allow_user_model_override: true,
  })
  vi.mocked(api.updateAdminLimits).mockImplementation(async (cfg) => cfg)
  vi.mocked(api.adminProviders).mockResolvedValue([
    {
      provider_id: 'openrouter',
      display_name: 'OpenRouter',
      kind: 'openrouter',
      base_url: 'https://openrouter.ai/api/v1',
      has_api_key: true,
      api_key_hint: '…9876',
      models: [],
      enabled: true,
      updated_at: '2026-12-30T00:00:00Z',
    },
  ])
  vi.mocked(api.testAdminProvider).mockResolvedValue({ ok: true, latency_ms: 42, model_count: 10, error: null })
  vi.mocked(api.adminUsers).mockResolvedValue([])
  vi.mocked(api.starterState).mockResolvedValue({
    digests: [],
    starter_questions: [],
    recent_datasets: [],
    recent_documents: [],
  } as never)
})

describe('SettingsWorkspace', () => {
  it('hides admin sections from viewer role', async () => {
    render(<SettingsWorkspace principal={viewer} theme="light" onToggleTheme={() => {}} />)
    await waitFor(() => expect(screen.getByTestId('settings-my-preferences')).toBeTruthy())
    expect(screen.queryByTestId('settings-nav-limits')).toBeNull()
    expect(screen.queryByTestId('settings-nav-users')).toBeNull()
    expect(screen.queryByTestId('settings-nav-providers')).toBeNull()
  })

  it('allows admin to update live limits and test a provider', async () => {
    render(
      <SettingsWorkspace
        principal={admin}
        theme="light"
        onToggleTheme={() => {}}
        initialSection="limits"
      />,
    )
    const input = await screen.findByTestId('limit-input-max_steps')
    fireEvent.change(input, { target: { value: '12' } })
    fireEvent.click(screen.getByTestId('save-limits-btn'))
    await waitFor(() => expect(api.updateAdminLimits).toHaveBeenCalledWith(expect.objectContaining({ max_steps: 12 })))
    expect(await screen.findByTestId('limits-saved-banner')).toBeTruthy()

    fireEvent.click(screen.getByTestId('settings-nav-providers'))
    const testBtn = await screen.findByTestId('test-provider-openrouter')
    expect(screen.getByText(/Key …9876/)).toBeTruthy()
    fireEvent.click(testBtn)
    await waitFor(() => expect(api.testAdminProvider).toHaveBeenCalledWith('openrouter'))
    expect(await screen.findByText(/Connected in 42ms/)).toBeTruthy()
  })
})

describe('AskSurface 429 budget banner', () => {
  it('renders clear monthly quota banner on HTTP 429', async () => {
    render(
      <AskSurface
        projectId="prj_default"
        datasets={[]}
        documents={[]}
        webEnabled={false}
        refreshKey="0"
        busy={false}
        prompt=""
        onPromptChange={() => {}}
        onAsk={async () => {}}
        onSourcesChanged={() => {}}
        error="User usr_a1 exceeded monthly token budget"
        errorStatus={429}
      />,
    )
    const banner = await screen.findByTestId('budget-exceeded-banner')
    expect(banner.textContent).toContain('Monthly quota reached')
  })
})
