// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ModelSelectorPill } from './ModelSelectorPill'

vi.mock('../api/client', () => ({
  api: {
    availableModels: vi.fn(),
    mySettings: vi.fn(),
  },
}))

import { api } from '../api/client'

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.availableModels).mockResolvedValue([
    {
      model_id: 'openrouter/free',
      provider_id: 'openrouter',
      display_name: 'OpenRouter Free',
      tier: 'fast',
      context_window: 128000,
      input_cost_per_1m_usd: 0,
      output_cost_per_1m_usd: 0,
      user_selectable: true,
      supports_vision: false,
    },
    {
      model_id: 'claude-sonnet-4',
      provider_id: 'anthropic',
      display_name: 'Claude Sonnet 4',
      tier: 'reasoning',
      context_window: 200000,
      input_cost_per_1m_usd: 3,
      output_cost_per_1m_usd: 15,
      user_selectable: true,
      supports_vision: true,
    },
  ])
  vi.mocked(api.mySettings).mockResolvedValue({
    default_model_id: 'claude-sonnet-4',
    preferences: { default_model_id: 'claude-sonnet-4' },
  } as never)
})

describe('ModelSelectorPill', () => {
  it('preselects user default model and switches cleanly', async () => {
    const onChange = vi.fn()
    render(<ModelSelectorPill value="" onChange={onChange} />)
    const select = await screen.findByTestId('model-selector-pill')
    await waitFor(() => expect(onChange).toHaveBeenCalledWith('claude-sonnet-4'))
    fireEvent.change(select, { target: { value: 'openrouter/free' } })
    expect(onChange).toHaveBeenCalledWith('openrouter/free')
  })
})
