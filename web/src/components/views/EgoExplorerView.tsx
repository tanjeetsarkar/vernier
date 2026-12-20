import { useMemo, useState } from 'react'

import { neighborGroups, type EgoGraph } from '../../lib/egoGraph'

/**
 * Phone-sized graph: one focal entity card, its one-hop neighbours grouped by relation, tap a
 * neighbour to recenter, and a breadcrumb trail back. Used for `ego_explorer` views and for
 * `graph` views below 768px.
 */
export function EgoExplorerView({ graph, focal, onCurrent }: {
  graph: EgoGraph
  focal: string
  onCurrent?: (id: string) => void
}) {
  const [trail, setTrail] = useState<string[]>([focal])
  const current = trail[trail.length - 1]
  const byId = useMemo(() => new Map(graph.nodes.map((n) => [n.id, n])), [graph])
  const node = byId.get(current)
  const groups = useMemo(() => neighborGroups(graph, current), [graph, current])
  const degree = groups.reduce((sum, g) => sum + g.members.length, 0)

  const recenter = (id: string) => {
    const at = trail.indexOf(id)
    setTrail(at >= 0 ? trail.slice(0, at + 1) : [...trail, id])
    onCurrent?.(id)
  }

  return (
    <div className="min-w-0 space-y-2" data-testid="ego-explorer">
      {trail.length > 1 && (
        <nav aria-label="Explored entities" className="flex items-center gap-1 overflow-x-auto text-xs whitespace-nowrap" data-testid="ego-breadcrumb">
          {trail.map((id, i) => (
            <span key={`${id}-${i}`} className="flex items-center gap-1">
              {i > 0 && <span className="text-slate-300">›</span>}
              {i === trail.length - 1 ? (
                <span className="font-semibold text-slate-800" aria-current="true">
                  {byId.get(id)?.label ?? id}
                </span>
              ) : (
                <button type="button" className="min-h-8 text-indigo-600 underline-offset-2 hover:underline" onClick={() => recenter(id)}>
                  {byId.get(id)?.label ?? id}
                </button>
              )}
            </span>
          ))}
        </nav>
      )}
      <div className="rounded-md border-2 border-slate-800 px-3 py-2" data-testid="ego-focal">
        <div className="flex items-center gap-2">
          <span className="min-w-0 flex-1 truncate font-semibold text-slate-900">{node?.label ?? current}</span>
          <span className="shrink-0 rounded bg-slate-100 px-1.5 text-[11px] uppercase text-slate-500">{node?.type ?? 'entity'}</span>
        </div>
        {node?.summary && <p className="mt-0.5 text-xs text-slate-600">{node.summary}</p>}
        <p className="mt-0.5 text-[11px] text-slate-400">
          {degree} connection{degree === 1 ? '' : 's'}
        </p>
      </div>
      {groups.map((group) => (
        <section key={group.key}>
          <h4 className="mb-1 text-[11px] uppercase tracking-wide text-slate-500">
            {group.direction === 'outbound' ? `${group.relation} →` : `← ${group.relation}`}
          </h4>
          <div className="flex flex-wrap gap-1.5">
            {group.members.map(({ node: n, edge }) => (
              <button
                key={n.id}
                type="button"
                data-testid="ego-neighbor"
                className="flex min-h-9 max-w-full items-center gap-1.5 rounded-full border border-slate-300 px-3 text-xs text-slate-700 active:bg-slate-100"
                onClick={() => recenter(n.id)}
              >
                <span className="truncate">{n.label}</span>
                <span className="text-[10px] uppercase text-slate-400">{n.type}</span>
                {edge.evidence && edge.evidence.length > 0 && (
                  <span className="rounded bg-slate-100 px-1 text-[10px] text-slate-500" title={edge.evidence.join('\n')}>
                    {edge.evidence.length} doc{edge.evidence.length === 1 ? '' : 's'}
                  </span>
                )}
              </button>
            ))}
          </div>
        </section>
      ))}
      {groups.length === 0 && <p className="text-xs text-slate-400">No known connections for this entity in this view.</p>}
    </div>
  )
}
