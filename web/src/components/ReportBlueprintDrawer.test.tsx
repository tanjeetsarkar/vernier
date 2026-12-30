// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import type { ReportBlueprint } from '../api/reportTypes'
import { ReportBlueprintDrawer } from './ReportBlueprintDrawer'

const BP: ReportBlueprint = {
  report_id: 'rpt_1',
  project_id: 'prj_1',
  title: 'Procurement Brief',
  pack_id: 'general',
  version: 1,
  max_slots: 3,
  slots: [
    {
      slot_id: 'exec_summary',
      title: 'Executive Summary',
      purpose: 'Top line summary',
      order: 0,
      allowed_block_kinds: ['executive_summary'],
      preferred_viz_types: [],
      merge_policy: 'merge_in_place',
      locked: false,
      status: 'populated',
    },
    {
      slot_id: 'risks',
      title: 'Risks & Gaps',
      purpose: 'Key risks',
      order: 1,
      allowed_block_kinds: ['pros_cons'],
      preferred_viz_types: [],
      merge_policy: 'merge_in_place',
      locked: false,
      status: 'populated',
    },
  ],
  evolution_log: [],
  updated_at: '2026-12-30T10:00:00Z',
}

describe('ReportBlueprintDrawer', () => {
  it('supports locking, reordering, adding up to max_slots, and saving', async () => {
    vi.spyOn(api, 'reportBlueprint').mockResolvedValue(BP)
    const updateSpy = vi.spyOn(api, 'updateReportBlueprint').mockImplementation(async (_pid, body) => ({
      ...BP,
      version: 2,
      slots: body.slots,
    }))
    const onSaved = vi.fn()

    render(<ReportBlueprintDrawer projectId="prj_1" onSaved={onSaved} />)
    await screen.findByTestId('blueprint-drawer')

    // Lock executive summary and move Risks up.
    fireEvent.click(screen.getByTestId('blueprint-lock-exec_summary'))
    fireEvent.click(screen.getByLabelText('Move Risks & Gaps up'))

    // Add 3rd slot -> hits max_slots=3 and disables Add button.
    const addBtn = screen.getByTestId('blueprint-add-slot') as HTMLButtonElement
    fireEvent.click(addBtn)
    expect(addBtn.disabled).toBe(true)

    fireEvent.click(screen.getByTestId('blueprint-save'))
    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1))
    const sentSlots = updateSpy.mock.calls[0][1].slots
    expect(sentSlots[0].slot_id).toBe('risks')
    expect(sentSlots[1].slot_id).toBe('exec_summary')
    expect(sentSlots[1].locked).toBe(true)
    expect(sentSlots).toHaveLength(3)
    expect(onSaved).toHaveBeenCalled()
  })
})
