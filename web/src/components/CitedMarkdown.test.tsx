// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { Citation, ExecutionProvenance } from '../api/types'
import { SheetProvider } from './BottomSheet'
import { CitedMarkdown } from './CitedMarkdown'

const DOC = 'doc_' + 'a'.repeat(32)
const DS = 'ds_' + 'b'.repeat(32)
const OTHER = 'doc_' + 'c'.repeat(32)

const citations: Citation[] = [
  { id: DOC, kind: 'document', title: 'Port strike', source_uri: 'https://news.example.com/strike' },
  { id: DS, kind: 'dataset', title: 'sample_sales', source_uri: 'file://sample_sales.csv' },
]

const passage = (n: number, source_id: string, excerpt: string) => ({
  citation_index: n,
  source_id,
  source_title: source_id,
  source_uri: 'https://example.com',
  ingested_at: new Date().toISOString(),
  excerpt,
})

const provenance: ExecutionProvenance = {
  sql_queries: [],
  rows_analyzed: null,
  total_rows: null,
  sampled: false,
  filters_applied: [],
  // [2] carries a passage from a source that is NOT the second citation: it must never be shown.
  passages: [passage(1, DOC, 'Dockworkers at the port walked out on July 3.'), passage(2, OTHER, 'unrelated text')],
  uncertainty_flags: [],
  data_freshness: {},
}

const TEXT = `Revenue fell [${DS}] after the strike [${DOC}]. Again [${DOC}].`

function renderAnswer() {
  return render(
    <SheetProvider>
      <CitedMarkdown text={TEXT} citations={citations} provenance={provenance} />
    </SheetProvider>,
  )
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('CitedMarkdown', () => {
  it('renders numbered pills by citation order and a source badge strip', () => {
    renderAnswer()
    const pills = screen.getAllByTestId('citation')
    expect(pills.map((p) => p.textContent)).toEqual(['[2]', '[1]', '[1]'])
    expect(screen.getAllByTestId('source-badge')).toHaveLength(2)
  })

  it('opens the exact retrieved passage for a pill', () => {
    renderAnswer()
    fireEvent.click(screen.getAllByTestId('citation')[1])
    const pop = screen.getByTestId('citation-popover')
    expect(within(pop).getByTestId('cited-passage').textContent).toContain('walked out on July 3')
  })

  it('never shows a passage that belongs to a different source', () => {
    renderAnswer()
    fireEvent.click(screen.getAllByTestId('citation')[0])
    const pop = screen.getByTestId('citation-popover')
    expect(within(pop).queryByTestId('cited-passage')).toBeNull()
    expect(within(pop).getByTestId('no-passage').textContent).toContain('sample_sales')
    expect(pop.textContent).not.toContain('unrelated text')
  })

  it('uses the bottom sheet instead of a popover on phones', () => {
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query.includes('max-width'),
      addEventListener: () => {},
      removeEventListener: () => {},
    }))
    renderAnswer()
    fireEvent.click(screen.getAllByTestId('citation')[1])
    expect(screen.queryByTestId('citation-popover')).toBeNull()
    expect(within(screen.getByTestId('bottom-sheet')).getByTestId('cited-passage')).toBeTruthy()
  })
})
