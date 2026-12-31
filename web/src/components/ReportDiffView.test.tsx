// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import type { LivingReport, ReportVersionDiff } from '../api/reportTypes'
import { ReportDiffView } from './ReportDiffView'

const DIFF: ReportVersionDiff = {
  id: 'dif_1',
  report_id: 'rpt_1',
  from_version: 1,
  to_version: 2,
  run_id: 'run_2',
  trigger_reason: 'user_run',
  summary: 'Updated 1 (Key Metrics); staged 1 suggestion(s) for locked section(s)',
  block_diffs: [
    {
      slot_id: 'key_metrics',
      block_id: 'kpi_strip',
      title: 'Key Metrics',
      change_type: 'updated',
      before_excerpt: 'Revenue: $100',
      after_excerpt: 'Revenue: $125',
      kpi_deltas: [{ label: 'Revenue', before: '$100', after: '$125', delta_pct: 25 }],
      new_source_ids: ['ds_2'],
      why_changed: 'Refreshed Q3 revenue.',
      status: 'applied',
    },
    {
      slot_id: 'strengths_and_risks',
      block_id: 'pros_cons',
      title: 'Strengths & Risks',
      change_type: 'locked_suggestion',
      before_excerpt: 'Existing risk',
      after_excerpt: 'Bid rotation risk',
      kpi_deltas: [],
      new_source_ids: ['doc_9'],
      why_changed: 'Locked slot staged suggestion.',
      status: 'pending',
    },
  ],
  created_at: '2026-12-30T10:00:00Z',
}

describe('ReportDiffView', () => {
  it('renders KPI deltas and applies pending locked suggestion', async () => {
    vi.spyOn(api, 'reportDiff').mockResolvedValue(DIFF)
    const applySpy = vi.spyOn(api, 'applyLockedSuggestion').mockResolvedValue({} as LivingReport)
    const onChanged = vi.fn()

    render(
      <ReportDiffView
        projectId="prj_1"
        versions={[
          { report_id: 'rpt_1', version: 1, changed_block_ids: [], patch_summary: [], run_id: null, created_at: '' },
          { report_id: 'rpt_1', version: 2, changed_block_ids: [], patch_summary: [], run_id: null, created_at: '' },
        ]}
        latestVersion={2}
        onSuggestionChanged={onChanged}
      />,
    )

    await screen.findByTestId('diff-card-key_metrics')
    expect(screen.getByTestId('diff-kpi-deltas').textContent).toContain('+25%')

    fireEvent.click(screen.getByTestId('diff-apply-strengths_and_risks'))
    await waitFor(() => expect(applySpy).toHaveBeenCalledWith('prj_1', 'dif_1', 'strengths_and_risks'))
    expect(onChanged).toHaveBeenCalled()
  })
})
