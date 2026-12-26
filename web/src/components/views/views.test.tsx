// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { ComparisonMatrixSpec } from '../../api/types'
import { SheetProvider } from '../BottomSheet'
import { ComparisonMatrixView } from './ComparisonMatrixView'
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
