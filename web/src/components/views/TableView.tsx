import { createColumnHelper, tableFeatures, useTable } from '@tanstack/react-table'
import { useMemo } from 'react'

type Row = unknown[]
const features = tableFeatures({})
const helper = createColumnHelper<typeof features, Row>()

const show = (value: unknown): string =>
  value === null || value === undefined ? '—' : typeof value === 'object' ? JSON.stringify(value) : String(value)

export function TableView({ columns, rows }: { columns: string[]; rows: Row[] }) {
  const defs = useMemo(
    () =>
      helper.columns(
        columns.map((name, i) =>
          helper.accessor((row: Row) => show(row[i]), { id: `${i}:${name}`, header: name }),
        ),
      ),
    [columns],
  )
  const table = useTable({ features, columns: defs, data: rows })
  return (
    <div className="max-h-96 overflow-auto rounded border border-slate-200" data-testid="table">
      <table className="min-w-full text-xs">
        <thead className="sticky top-0 bg-slate-100">
          {table.getHeaderGroups().map((group) => (
            <tr key={group.id}>
              {group.headers.map((header) => (
                <th key={header.id} className="px-2 py-1 text-left font-semibold text-slate-600">
                  <table.FlexRender header={header} />
                </th>
              ))}
            </tr>
          ))}
        </thead>
        <tbody>
          {table.getRowModel().rows.map((row) => (
            <tr key={row.id} className="odd:bg-white even:bg-slate-50">
              {row.getAllCells().map((cell) => (
                <td key={cell.id} className="px-2 py-1 font-mono text-slate-700">
                  <table.FlexRender cell={cell} />
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
