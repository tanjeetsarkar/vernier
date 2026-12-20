import { useState } from 'react'

import type { ComparisonMatrixSpec, MatrixValue } from '../../api/types'
import { useIsCompact } from '../../lib/useMediaQuery'

const cell = (v: MatrixValue) => (v === null ? '—' : typeof v === 'boolean' ? (v ? 'Yes' : 'No') : typeof v === 'number' ? v.toLocaleString() : v)
const WIN = 'bg-emerald-50 font-semibold text-emerald-800'

/**
 * Side-by-side comparison. Desktop: one table, sticky label column, winners highlighted. Below
 * 640px: pick two entities and read each group as an accordion with two value columns.
 */
export function ComparisonMatrixView({ spec }: { spec: ComparisonMatrixSpec }) {
  const compact = useIsCompact()
  return compact ? <CompactMatrix spec={spec} /> : <WideMatrix spec={spec} />
}

function WideMatrix({ spec }: { spec: ComparisonMatrixSpec }) {
  return (
    <div className="max-h-96 overflow-auto rounded border border-slate-200" data-testid="comparison-matrix">
      <table className="min-w-full text-xs">
        <thead className="sticky top-0 z-[2] bg-slate-100">
          <tr>
            <th className="sticky left-0 bg-slate-100 px-2 py-1 text-left font-semibold text-slate-600" />
            {spec.entities.map((e) => (
              <th key={e} className="px-2 py-1 text-left font-semibold text-slate-700">
                {e}
              </th>
            ))}
          </tr>
        </thead>
        {spec.groups.map((g) => (
          <tbody key={g.group}>
            <tr>
              <th colSpan={spec.entities.length + 1} className="bg-slate-50 px-2 py-1 text-left text-[11px] uppercase tracking-wide text-slate-500">
                {g.group}
              </th>
            </tr>
            {g.rows.map((row) => (
              <tr key={row.label} className="border-t border-slate-100">
                <th scope="row" className="sticky left-0 bg-white px-2 py-1 text-left font-normal text-slate-600 shadow-[2px_0_0_0_rgb(226_232_240)]">
                  {row.label}
                </th>
                {row.values.map((v, i) => (
                  <td key={i} className={`px-2 py-1 ${row.winner_idx === i ? WIN : 'text-slate-700'}`} data-winner={row.winner_idx === i || undefined}>
                    {cell(v)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        ))}
      </table>
    </div>
  )
}

function CompactMatrix({ spec }: { spec: ComparisonMatrixSpec }) {
  const [pair, setPair] = useState<[number, number]>([0, 1])
  const pick = (slot: 0 | 1, idx: number) => setPair((p) => (slot === 0 ? [idx, p[1]] : [p[0], idx]))
  return (
    <div className="space-y-2" data-testid="comparison-matrix-compact">
      <div className="grid grid-cols-2 gap-2">
        {([0, 1] as const).map((slot) => (
          <select
            key={slot}
            aria-label={`Compare entity ${slot + 1}`}
            className="min-h-9 min-w-0 rounded border border-slate-300 px-1 text-xs"
            value={pair[slot]}
            onChange={(e) => pick(slot, Number(e.target.value))}
          >
            {spec.entities.map((e, i) => (
              <option key={e} value={i}>
                {e}
              </option>
            ))}
          </select>
        ))}
      </div>
      {spec.groups.map((g, gi) => (
        <details key={g.group} open={gi === 0} className="rounded border border-slate-200">
          <summary className="cursor-pointer px-2 py-1.5 text-xs font-semibold text-slate-700">{g.group}</summary>
          <dl className="divide-y divide-slate-100 text-xs">
            {g.rows.map((row) => (
              <div key={row.label} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_minmax(0,1fr)] gap-1 px-2 py-1">
                <dt className="text-slate-500">{row.label}</dt>
                {pair.map((idx, k) => (
                  <dd key={k} className={`min-w-0 break-words rounded px-1 ${row.winner_idx === idx ? WIN : 'text-slate-700'}`}>
                    {cell(row.values[idx] ?? null)}
                  </dd>
                ))}
              </div>
            ))}
          </dl>
        </details>
      ))}
    </div>
  )
}
