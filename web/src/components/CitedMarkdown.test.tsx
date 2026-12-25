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

  it('renders GFM tables with alignment, scroll wrapper, inline formatting, and citations', () => {
    const md = [
      'Summary before table:',
      '',
      '| Region | Revenue | Status | Notes |',
      '| :--- | ---: | :---: | --- |',
      `| **Northeast** | $41,200 | ~~At risk~~ | Port strike [${DOC}] |`,
      `| Midwest | $28,400 | OK | \`sample_sales\` [${DS}] |`,
    ].join('\n')

    render(
      <SheetProvider>
        <CitedMarkdown text={md} citations={citations} provenance={provenance} />
      </SheetProvider>,
    )

    const wrap = screen.getByTestId('markdown-table-wrap')
    expect(wrap.className).toContain('overflow-x-auto')

    const table = within(wrap).getByRole('table')
    const headers = within(table).getAllByRole('columnheader')
    expect(headers.map((h) => h.textContent)).toEqual(['Region', 'Revenue', 'Status', 'Notes'])
    expect(headers[0].className).toContain('text-left')
    expect(headers[1].className).toContain('text-right')
    expect(headers[2].className).toContain('text-center')

    const rows = within(table).getAllByRole('row')
    expect(rows).toHaveLength(3)
    const firstCells = within(rows[1]).getAllByRole('cell')
    expect(firstCells[1].className).toContain('text-right')
    expect(firstCells[2].querySelector('del')?.textContent).toBe('At risk')
    expect(firstCells[0].querySelector('strong')?.textContent).toBe('Northeast')

    const pills = within(table).getAllByTestId('citation')
    expect(pills.map((p) => p.textContent)).toEqual(['[1]', '[2]'])
    fireEvent.click(pills[0])
    expect(within(screen.getByTestId('citation-popover')).getByTestId('cited-passage').textContent).toContain(
      'walked out on July 3',
    )
  })

  it('renders headings, blockquotes, task lists, autolinks, and leaves code/URL IDs untouched', () => {
    const md = [
      '## Key findings',
      '',
      '> Demand dipped briefly.',
      '',
      '- [x] Check port logs',
      '- [ ] Review supplier mix',
      '',
      `Inline code: \`${DS}\` and link: [external](https://example.com/${DOC}) and [${DOC}](https://example.org).`,
      '',
      'Bare URL: https://example.net/report',
      '',
      '```sql',
      `-- source ${DS}`,
      'SELECT * FROM sales;',
      '```',
      '',
      `Actual citation: [${DOC}]`,
      '',
      'Footnote ref[^1]',
      '',
      '[^1]: Footnote body.',
    ].join('\n')

    render(
      <SheetProvider>
        <CitedMarkdown text={md} citations={citations} provenance={provenance} />
      </SheetProvider>,
    )

    expect(screen.getByRole('heading', { level: 2, name: 'Key findings' })).toBeTruthy()
    expect(screen.getByText('Demand dipped briefly.').closest('blockquote')).toBeTruthy()

    const checkboxes = screen.getAllByRole('checkbox') as HTMLInputElement[]
    expect(checkboxes.map((c) => c.checked)).toEqual([true, false])
    expect(checkboxes[0].closest('ul')?.className).toContain('list-none')

    expect(screen.getByText(DS).tagName).toBe('CODE')
    expect(screen.getByRole('link', { name: 'external' }).getAttribute('href')).toBe(`https://example.com/${DOC}`)
    expect(screen.getByRole('link', { name: DOC }).getAttribute('href')).toBe('https://example.org')
    expect(screen.getByRole('link', { name: 'https://example.net/report' }).getAttribute('target')).toBe('_blank')
    expect(screen.getByText(/SELECT \* FROM sales;/).tagName).toBe('CODE')

    // Only the standalone citation outside code/links/URLs becomes a citation pill.
    expect(screen.getAllByTestId('citation').map((p) => p.textContent)).toEqual(['[1]'])

    // Same-page footnote jump link does not open a new tab.
    const fnLink = screen.getByRole('link', { name: '1' })
    expect(fnLink.getAttribute('href')).toMatch(/^#user-content-fn-/)
    expect(fnLink.getAttribute('target')).toBeNull()
  })
})
