// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { AskSurface } from './AskSurface'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('shows at most 3 starter chips and handles inline CSV upload progress', async () => {
  const onAsk = vi.fn(async () => {})
  const onSourcesChanged = vi.fn()
  const fetch = vi.fn(async (path: string) => {
    if (path.includes('/v1/workspace/starter-state')) {
      return Response.json({
        digests: [],
        starter_questions: [
          { label: 'One', prompt: 'p1', intent_hint: 'analytics' },
          { label: 'Two', prompt: 'p2', intent_hint: 'research' },
          { label: 'Three', prompt: 'p3', intent_hint: 'hybrid' },
          { label: 'Four', prompt: 'p4', intent_hint: 'decision' },
        ],
      })
    }
    if (path === '/v1/ingest/upload') {
      return Response.json({
        plugin: 'local_dataset',
        documents: [],
        datasets: [{ id: 'ds_1', name: 'sales', row_count: 42, columns: [], source_plugin: 'local_dataset', source_uri: 'sales.csv', ingested_at: '' }],
        skipped_duplicates: 0,
        warnings: [],
        digests: [],
      })
    }
    throw new Error(`unexpected ${path}`)
  })
  vi.stubGlobal('fetch', fetch)

  render(
    <AskSurface
      projectId="prj_default"
      datasets={[]}
      documents={[]}
      webEnabled={true}
      refreshKey="0:0"
      busy={false}
      prompt=""
      onPromptChange={() => {}}
      onAsk={onAsk}
      onSourcesChanged={onSourcesChanged}
    />,
  )

  await waitFor(() => expect(screen.getAllByTestId('starter-chip')).toHaveLength(3))
  expect(screen.getByTestId('ask-context-pill').textContent).toBe('Web search ready')

  const file = new File(['a,b\n1,2\n'], 'sales.csv', { type: 'text/csv' })
  fireEvent.change(screen.getByTestId('ask-upload-input'), { target: { files: [file] } })
  await screen.findByText('Validated 42 rows from sales.csv')
  expect(onSourcesChanged).toHaveBeenCalledTimes(1)
})

it('routes PDF uploads to docling_parser with inline progress', async () => {
  const onSourcesChanged = vi.fn()
  const fetch = vi.fn(async (path: string, init?: RequestInit) => {
    if (path.includes('/v1/workspace/starter-state')) return Response.json({ digests: [], starter_questions: [] })
    if (path === '/v1/ingest/upload') {
      const form = init?.body as FormData
      expect(form.get('plugin')).toBe('docling_parser')
      return Response.json({
        plugin: 'docling_parser',
        documents: [{ id: 'doc_pdf', title: 'Report', source_plugin: 'docling_parser', source_uri: 'report.pdf', ingested_at: '', published_at: null }],
        datasets: [],
        skipped_duplicates: 0,
        warnings: [],
        digests: [],
      })
    }
    throw new Error(`unexpected ${path}`)
  })
  vi.stubGlobal('fetch', fetch)
  render(
    <AskSurface
      projectId="prj_default"
      datasets={[]}
      documents={[]}
      webEnabled={false}
      refreshKey="0:0"
      busy={false}
      prompt=""
      onPromptChange={() => {}}
      onAsk={async () => {}}
      onSourcesChanged={onSourcesChanged}
    />,
  )
  const file = new File(['%PDF-1.4'], 'report.pdf', { type: 'application/pdf' })
  fireEvent.change(screen.getByTestId('ask-upload-input'), { target: { files: [file] } })
  await screen.findByText('Indexed 1 document(s) from report.pdf')
  expect(onSourcesChanged).toHaveBeenCalledTimes(1)
})
