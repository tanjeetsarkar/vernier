import { createColumnHelper, tableFeatures, useTable } from '@tanstack/react-table'
import { useMemo, useState } from 'react'

import { showValue } from '../../lib/format'
import { useSheet } from '../../lib/sheet'
import { useIsCompact } from '../../lib/useMediaQuery'
import { FieldList } from './FieldList'

type Row = unknown[]
const features = tableFeatures({})
const helper = createColumnHelper<typeof features, Row>()
const MOBILE_COLUMNS = 4
const CARD_PAGE = 30

/**
 * Below 640px rows render as tappable cards (first column as title, next two as fields) and the
 * full row opens in a sheet. Table mode pins the first column and, on phones, shows at most four
 * columns with a picker for the rest.
 */
export function TableView({ columns, rows }: { columns: string[]; rows: Row[] }) {
  const compact = useIsCompact()
  const [mode, setMode] = useState<'cards' | 'table' | null>(null)
  const effective = mode ?? (compact ? 'cards' : 'table')
  return (
    <div className="min-w-0">
      {compact && (
        <div className="mb-1.5 flex items-center justify-between text-[11px] text-slate-500">
          <span>
            {rows.length} row{rows.length === 1 ? '' : 's'}
          </span>
          <button
            type="button"
            data-testid="table-mode-toggle"
            className="min-h-9 rounded border border-slate-300 px-2.5 text-slate-700"
            onClick={() => setMode(effective === 'cards' ? 'table' : 'cards')}
          >
            {effective === 'cards' ? 'Table view' : 'Card view'}
          </button>
        </div>
      )}
      {effective === 'cards' ? (
        <RowCards columns={columns} rows={rows} />
      ) : (
        <PinnedTable columns={columns} rows={rows} limitColumns={compact} />
      )}
    </div>
  )
}

function RowCards({ columns, rows }: { columns: string[]; rows: Row[] }) {
  const sheet = useSheet()
  const [limit, setLimit] = useState(CARD_PAGE)
  const primary = columns.slice(1, 3)
  return (
    <div className="space-y-1.5" data-testid="table-cards">
      {rows.slice(0, limit).map((row, r) => (
        <button
          key={r}
          type="button"
          data-testid="table-card"
          className="block w-full rounded-md border border-slate-200 px-3 py-2 text-left active:bg-slate-50"
          onClick={() => sheet.open(showValue(row[0]), <FieldList fields={columns.map((c, i) => [c, row[i]])} />)}
        >
          <div className="truncate text-sm font-medium text-slate-800">{showValue(row[0])}</div>
          <div className="mt-0.5 flex flex-wrap gap-x-3 text-xs text-slate-500">
            {primary.map((c, i) => (
              <span key={c} className="min-w-0 truncate">
                {c}: <span className="font-mono text-slate-700">{showValue(row[i + 1])}</span>
              </span>
            ))}
          </div>
        </button>
      ))}
      {rows.length > limit && (
        <button type="button" className="w-full py-2 text-xs text-indigo-600" onClick={() => setLimit(limit + CARD_PAGE)}>
          Show {Math.min(CARD_PAGE, rows.length - limit)} more of {rows.length - limit}
        </button>
      )}
    </div>
  )
}

function PinnedTable({ columns, rows, limitColumns }: { columns: string[]; rows: Row[]; limitColumns: boolean }) {
  const [picked, setPicked] = useState<number[]>(() => columns.slice(1, MOBILE_COLUMNS).map((_, i) => i + 1))
  const visible = useMemo(
    () => (limitColumns ? [0, ...picked.filter((i) => i < columns.length)] : columns.map((_, i) => i)),
    [limitColumns, picked, columns],
  )
  const defs = useMemo(
    () =>
      helper.columns(
        visible.map((i) => helper.accessor((row: Row) => showValue(row[i]), { id: `${i}:${columns[i]}`, header: columns[i] })),
      ),
    [visible, columns],
  )
  const table = useTable({ features, columns: defs, data: rows })
  const toggle = (i: number) =>
    setPicked((prev) =>
      prev.includes(i) ? prev.filter((p) => p !== i) : prev.length < MOBILE_COLUMNS - 1 ? [...prev, i].sort((a, b) => a - b) : prev,
    )
  const pin = 'sticky left-0 z-[1] shadow-[2px_0_0_0_rgb(226_232_240)]'
  return (
    <>
      {limitColumns && columns.length > MOBILE_COLUMNS && (
        <details className="mb-1.5 text-xs" data-testid="column-picker">
          <summary className="cursor-pointer text-slate-600">
            Columns ({visible.length} of {columns.length})
          </summary>
          <div className="mt-1 flex flex-wrap gap-1.5">
            {columns.slice(1).map((c, k) => (
              <label key={c} className="flex min-h-9 items-center gap-1 rounded border border-slate-200 px-2">
                <input type="checkbox" checked={picked.includes(k + 1)} onChange={() => toggle(k + 1)} />
                {c}
              </label>
            ))}
          </div>
        </details>
      )}
      <div className="max-h-96 overflow-auto rounded border border-slate-200" data-testid="table">
        <table className="min-w-full text-xs">
          <thead className="sticky top-0 z-[2] bg-slate-100">
            {table.getHeaderGroups().map((group) => (
              <tr key={group.id}>
                {group.headers.map((header, h) => (
                  <th key={header.id} className={`bg-slate-100 px-2 py-1 text-left font-semibold whitespace-nowrap text-slate-600 ${h === 0 ? pin : ''}`}>
                    <table.FlexRender header={header} />
                  </th>
                ))}
              </tr>
            ))}
          </thead>
          <tbody>
            {table.getRowModel().rows.map((row, r) => (
              <tr key={row.id}>
                {row.getAllCells().map((cell, c) => (
                  <td
                    key={cell.id}
                    className={`px-2 py-1 font-mono whitespace-nowrap text-slate-700 ${r % 2 ? 'bg-slate-50' : 'bg-white'} ${c === 0 ? pin : ''}`}
                    data-testid={c === 0 ? 'pinned-cell' : undefined}
                  >
                    <table.FlexRender cell={cell} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  )
}
