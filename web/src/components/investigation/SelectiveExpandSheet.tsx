import { useMemo, useState } from 'react'

import type { ExpandNeighbor } from '../../lib/boardGraph'

export function SelectiveExpandSheet({ neighbors, onConfirm }: { neighbors: ExpandNeighbor[]; onConfirm: (ids: string[]) => void }) {
  const [kind, setKind] = useState('')
  const [relation, setRelation] = useState('')
  const [limit, setLimit] = useState(5)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const kinds = [...new Set(neighbors.map((neighbor) => neighbor.kind))].sort()
  const relations = [...new Set(neighbors.map((neighbor) => neighbor.relation))].sort()
  const results = useMemo(() => neighbors.filter((neighbor) => (
    (!kind || neighbor.kind === kind) && (!relation || neighbor.relation === relation)
  )).sort((a, b) => b.degree - a.degree || a.label.localeCompare(b.label)), [neighbors, kind, relation])
  const matching = [...new Set(results.map(({ id }) => id))]
  const top = matching.slice(0, limit)
  const confirmed = matching.filter((id) => selected.has(id))

  return (
    <div className="min-w-0 space-y-3 text-sm" data-testid="board-selective-expand">
      <p className="text-slate-600">Choose neighbors to show without opening the entire hub.</p>
      <div className="grid grid-cols-2 gap-2">
        <label className="min-w-0">
          <span className="block">Entity type</span>
          <select value={kind} onChange={(event) => setKind(event.target.value)} className="w-full rounded border border-slate-300 p-1.5" data-testid="board-expand-kind">
            <option value="">All types</option>
            {kinds.map((value) => <option key={value}>{value}</option>)}
          </select>
        </label>
        <label className="min-w-0">
          <span className="block">Relation</span>
          <select value={relation} onChange={(event) => setRelation(event.target.value)} className="w-full rounded border border-slate-300 p-1.5" data-testid="board-expand-relation">
            <option value="">All relations</option>
            {relations.map((value) => <option key={value}>{value}</option>)}
          </select>
        </label>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <label>
          Top by degree{' '}
          <input type="number" min={1} max={Math.max(1, matching.length)} value={limit} onChange={(event) => setLimit(Math.max(1, Number(event.target.value)))} className="w-16 rounded border border-slate-300 p-1.5" />
        </label>
        <button type="button" onClick={() => setSelected(new Set(top))} disabled={!top.length} className="rounded border border-slate-300 p-1.5 disabled:opacity-50" data-testid="board-expand-top">Select top {top.length}</button>
      </div>
      <ul aria-label="Matching neighbors" className="max-h-[40vh] overflow-y-auto rounded border border-slate-200">
        {results.map(({ id, label, kind: type, relation: via, degree }) => (
          <li key={JSON.stringify([id, via])} className="border-b border-slate-100 last:border-0">
            <label className="flex min-h-11 items-center gap-2 px-2 py-1">
              <input type="checkbox" checked={selected.has(id)} onChange={(event) => {
                const checked = event.target.checked
                setSelected((prior) => {
                  const next = new Set(prior)
                  if (checked) next.add(id)
                  else next.delete(id)
                  return next
                })
              }} />
              <span className="min-w-0 flex-1 break-words">
                <span className="block font-medium">{label}</span>
                <span className="block text-xs text-slate-600">{type} · {via} · {degree} neighbors</span>
              </span>
            </label>
          </li>
        ))}
        {!results.length && <li className="p-2 text-slate-600">No matching neighbors.</li>}
      </ul>
      <button type="button" disabled={!confirmed.length} onClick={() => onConfirm(confirmed)} className="min-h-11 rounded bg-blue-700 px-3 font-semibold text-white disabled:opacity-50" data-testid="board-expand-confirm">
        Show {confirmed.length} {confirmed.length === 1 ? 'neighbor' : 'neighbors'}
      </button>
    </div>
  )
}
