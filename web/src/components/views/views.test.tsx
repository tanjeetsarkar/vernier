// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { ComparisonMatrixSpec, EgoExplorerSpec } from '../../api/types'
import { graphFromEgoSpec, graphFromFlow, hubNode } from '../../lib/egoGraph'
import { SheetProvider } from '../BottomSheet'
import { ComparisonMatrixView } from './ComparisonMatrixView'
import { EgoExplorerView } from './EgoExplorerView'
import { TableView } from './TableView'

const phone = () =>
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query.includes('max-width'),
    addEventListener: () => {},
    removeEventListener: () => {},
  }))

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const COLUMNS = ['month', 'region', 'product', 'supplier', 'revenue', 'units']
const ROWS = [
  ['2024-07', 'Northeast', 'Widgets', 'Acme Logistics', 41200, 210],
  ['2024-08', 'Northeast', 'Gadgets', 'Acme Logistics', 38900, 190],
]

describe('TableView', () => {
  it('renders cards on phones, opens the full row in a sheet, and toggles to a pinned table', () => {
    phone()
    render(
      <SheetProvider>
        <TableView columns={COLUMNS} rows={ROWS} />
      </SheetProvider>,
    )
    expect(screen.getAllByTestId('table-card')).toHaveLength(2)
    expect(screen.queryByTestId('table')).toBeNull()

    fireEvent.click(screen.getAllByTestId('table-card')[0])
    const sheet = screen.getByTestId('bottom-sheet')
    expect(within(sheet).getByText('Acme Logistics')).toBeTruthy()
    expect(within(sheet).getByText('41200')).toBeTruthy()
    fireEvent.click(screen.getByTestId('sheet-close'))

    fireEvent.click(screen.getByTestId('table-mode-toggle'))
    const table = screen.getByTestId('table')
    // Phones show at most four columns; the first stays pinned.
    expect(within(table).getAllByRole('columnheader')).toHaveLength(4)
    expect(screen.getAllByTestId('pinned-cell')[0].textContent).toBe('2024-07')
  })

  it('renders every column as a table on desktop', () => {
    render(<TableView columns={COLUMNS} rows={ROWS} />)
    expect(within(screen.getByTestId('table')).getAllByRole('columnheader')).toHaveLength(6)
    expect(screen.queryByTestId('table-mode-toggle')).toBeNull()
  })
})

describe('EgoExplorerView', () => {
  const graph = graphFromFlow(
    [
      { id: 'acme', data: { label: 'Acme Logistics', type: 'supplier' } },
      { id: 'ne', data: { label: 'Northeast', type: 'region' } },
      { id: 'strike', data: { label: 'Port strike', type: 'event' } },
      { id: 'gulf', data: { label: 'Gulf Freight', type: 'supplier' } },
    ],
    [
      { source: 'acme', target: 'ne', label: 'ships to' },
      { source: 'strike', target: 'acme', label: 'disrupts' },
      { source: 'gulf', target: 'ne', label: 'could serve' },
    ],
  )

  it('centres on the hub, recentres on tap, and walks back via the breadcrumb', () => {
    expect(hubNode(graph)).toBe('acme')
    render(<EgoExplorerView graph={graph} focal="acme" />)
    expect(screen.getByTestId('ego-focal').textContent).toContain('Acme Logistics')
    expect(screen.getByText('ships to →')).toBeTruthy()
    expect(screen.getByText('← disrupts')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: /Northeast/ }))
    expect(screen.getByTestId('ego-focal').textContent).toContain('Northeast')
    expect(screen.getAllByTestId('ego-neighbor').map((b) => b.textContent)).toEqual([
      expect.stringContaining('Gulf Freight'),
      expect.stringContaining('Acme Logistics'),
    ])

    fireEvent.click(within(screen.getByTestId('ego-breadcrumb')).getByRole('button', { name: 'Acme Logistics' }))
    expect(screen.getByTestId('ego-focal').textContent).toContain('Acme Logistics')
    expect(screen.queryByTestId('ego-breadcrumb')).toBeNull()
  })

  it('turns an ego_explorer spec into a star graph that keeps direction', () => {
    const spec: EgoExplorerSpec = {
      focal_entity_id: 'acme',
      focal_name: 'Acme Logistics',
      focal_type: 'supplier',
      focal_summary: null,
      neighbors: [
        { entity_id: 'strike', name: 'Port strike', entity_type: 'event', relation: 'disrupted by', direction: 'inbound', evidence_doc_ids: ['doc_1'], confidence: 1 },
      ],
    }
    expect(graphFromEgoSpec(spec).edges).toEqual([
      { source: 'strike', target: 'acme', relation: 'disrupted by', confidence: 1, evidence: ['doc_1'] },
    ])
  })
})

describe('ComparisonMatrixView', () => {
  const spec: ComparisonMatrixSpec = {
    entities: ['Acme', 'Gulf', 'Pacific'],
    groups: [{ group: 'Cost', rows: [{ label: 'Rate', values: [1.2, 1.4, 1.1], winner_idx: 2 }] }],
  }

  it('compares two picked entities on phones and keeps the winner highlight', () => {
    phone()
    render(<ComparisonMatrixView spec={spec} />)
    const [, second] = screen.getAllByRole('combobox')
    fireEvent.change(second, { target: { value: '2' } })
    const values = screen.getAllByRole('definition').map((d) => [d.textContent, d.className.includes('emerald')])
    expect(values).toEqual([
      ['1.2', false],
      ['1.1', true],
    ])
  })
})
