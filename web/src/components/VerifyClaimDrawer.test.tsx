// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import type { BlockProvenanceResponse } from '../api/reportTypes'
import { VerifyClaimDrawer } from './VerifyClaimDrawer'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

it('renders SQL queries, snapshots, sample rows, docs, and run lineage', async () => {
  const payload: BlockProvenanceResponse = {
    block_id: 'exec_summary',
    slot_id: 'exec_summary',
    title: 'Executive Summary',
    source_ids: ['ds_1', 'doc_1'],
    sql_queries: ['SELECT vendor, amount FROM contracts'],
    snapshots: [
      {
        dataset_id: 'ds_1',
        name: 'contracts',
        snapshot_id: 'snp_123',
        blob_hash: 'abcdef1234567890',
        row_count: 10,
        columns: ['vendor', 'amount'],
        sample_rows: [['Apex', 98000]],
      },
    ],
    documents: [
      {
        doc_id: 'doc_1',
        title: 'Registry PDF',
        source_uri: 'https://example.org/reg.pdf',
        archived_url: 'https://example.org/reg.pdf',
        ingested_at: '2026-12-30T12:00:00Z',
        content_hash: '1122334455667788',
        page_count: 3,
        excerpt: 'Shared director Jane Doe.',
      },
    ],
    rich_viz_backing: [],
    version_runs: [
      {
        run_id: 'run_1',
        version: 1,
        prompt: 'Audit contracts',
        rows_analyzed: 10,
        total_rows: 10,
        sampled: false,
        uncertainty_flags: ['stale_source'],
      },
    ],
  }
  vi.spyOn(api, 'blockProvenance').mockResolvedValue(payload)

  render(
    <VerifyClaimDrawer
      projectId="prj_default"
      blockId="exec_summary"
      blockTitle="Executive Summary"
    />,
  )

  await waitFor(() => expect(screen.getByTestId('verify-claim-drawer')).toBeTruthy())
  expect(screen.getByText('SELECT vendor, amount FROM contracts')).toBeTruthy()
  expect(screen.getByText(/snp_123/)).toBeTruthy()
  expect(screen.getByText('Registry PDF')).toBeTruthy()
  expect(screen.getByText('Shared director Jane Doe.')).toBeTruthy()
  expect(screen.getByText('stale_source')).toBeTruthy()
})

it('shows error banner when provenance endpoint fails without fallback', async () => {
  vi.spyOn(api, 'blockProvenance').mockRejectedValue(new Error('404 not found'))

  render(
    <VerifyClaimDrawer
      projectId="prj_default"
      blockId="missing"
      blockTitle="Missing"
    />,
  )

  await waitFor(() => expect(screen.getByTestId('verify-claim-error')).toBeTruthy())
  expect(screen.getByTestId('verify-claim-error').textContent).toContain('404 not found')
})
