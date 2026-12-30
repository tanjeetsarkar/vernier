// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import type { LivingReport } from '../api/reportTypes'
import { SheetProvider } from './BottomSheet'
import { ReportCanvas } from './ReportCanvas'

afterEach(cleanup)

const sampleReport: LivingReport = {
  report_id: 'rpt_1',
  project_id: 'prj_default',
  title: 'Supabase Intelligence Report',
  subject: 'Supabase',
  pack_id: 'software_tech',
  version: 2,
  covered_facets: ['Overview', 'Competitors'],
  updated_at: '2026-12-25T10:00:00Z',
  blocks: [
    {
      block_id: 'exec_summary',
      kind: 'executive_summary',
      title: 'Executive Summary',
      order: 0,
      payload: { markdown: 'Open-source Postgres developer platform.' },
      source_ids: ['doc_1'],
      updated_in_version: 1,
    },
    {
      block_id: 'kpi_strip',
      kind: 'kpi_strip',
      title: 'Key Metrics',
      order: 1,
      payload: { items: [{ label: 'Pro Tier', value: '$25/mo' }] },
      source_ids: ['doc_1'],
      updated_in_version: 1,
    },
    {
      block_id: 'matrix',
      kind: 'comparison_matrix',
      title: 'Competitors',
      order: 2,
      payload: {
        entities: ['Supabase', 'Neon'],
        groups: [{ group: 'Pricing', rows: [{ label: 'Free', values: ['500MB', '500MB'] }] }],
      },
      source_ids: ['doc_2'],
      updated_in_version: 2,
    },
    {
      block_id: 'pros_cons',
      kind: 'pros_cons',
      title: 'Strengths & Risks',
      order: 3,
      payload: {
        pros: [{ text: 'Full Postgres extensions', source_ids: ['doc_1'] }],
        cons: [{ text: 'Cold-start latency tradeoff', source_ids: ['doc_2'] }],
      },
      source_ids: ['doc_1', 'doc_2'],
      updated_in_version: 1,
    },
    {
      block_id: 'ontology_snap',
      kind: 'ontology_snapshot',
      title: 'Key Entities',
      order: 4,
      payload: { nodes: [{ label: 'Postgres', entity_type: 'Attribute' }] },
      source_ids: ['doc_1'],
      updated_in_version: 2,
    },
  ],
}

it('renders multi-block LivingReport, Updated in vN badge, and callbacks', () => {
  const onDismiss = vi.fn()
  const onAsk = vi.fn()
  const onOpenOntology = vi.fn()

  render(
    <SheetProvider>
      <ReportCanvas
        projectId="prj_default"
        report={sampleReport}
        loading={false}
        highlightedBlockIds={new Set(['matrix'])}
        onDismissHighlight={onDismiss}
        runViews={[]}
        provenance={null}
        statusPill={null}
        onAsk={onAsk}
        onOpenOntology={onOpenOntology}
      />
    </SheetProvider>,
  )

  expect(screen.getByTestId('report-canvas')).toBeTruthy()
  expect(screen.getByTestId('verify-block-exec_summary')).toBeTruthy()
  expect(screen.getByTestId('report-version-label').textContent).toBe('v2')
  expect(screen.getByTestId('kpi-strip')).toBeTruthy()
  expect(screen.getByTestId('comparison-matrix')).toBeTruthy()
  expect(screen.getByTestId('pros-cons-card')).toBeTruthy()
  expect(screen.getByText('Full Postgres extensions')).toBeTruthy()
  expect(screen.getByText('Cold-start latency tradeoff')).toBeTruthy()

  const badge = screen.getByTestId('updated-version-badge')
  expect(badge.textContent).toBe('Updated in v2')
  fireEvent.click(badge)
  expect(onDismiss).toHaveBeenCalledWith('matrix')

  fireEvent.click(screen.getByRole('button', { name: 'Open full Ontology →' }))
  expect(onOpenOntology).toHaveBeenCalledOnce()

  fireEvent.click(screen.getAllByRole('button', { name: 'Ask about this' })[0])
  expect(onAsk).toHaveBeenCalledWith(expect.stringContaining('Executive Summary'))
})
