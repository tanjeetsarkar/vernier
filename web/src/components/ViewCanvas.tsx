import type { Edge, Node } from '@xyflow/react'

import type { Citation, KpiItem, ViewSpec } from '../api/types'
import { CitedMarkdown } from './CitedMarkdown'
import { FreshnessStrip } from './FreshnessStrip'
import { TrustDrawer } from './TrustDrawer'
import { ChartView } from './views/ChartView'
import { GraphView } from './views/GraphView'
import { KpiStripView } from './views/KpiStripView'
import { TableView } from './views/TableView'

/** Dispatches each backend `ViewSpec` to its renderer; unknown kinds degrade to JSON. */
export function ViewCard({ view, citations }: { view: ViewSpec; citations?: Citation[] }) {
  const spec = view.spec
  let body
  switch (view.kind) {
    case 'chart':
      body = <ChartView option={spec} />
      break
    case 'table':
      body = <TableView columns={spec.columns as string[]} rows={spec.rows as unknown[][]} />
      break
    case 'graph':
      body = <GraphView nodes={spec.nodes as Node[]} edges={spec.edges as Edge[]} />
      break
    case 'kpi_strip':
      body = <KpiStripView items={(spec.items as KpiItem[] | undefined) ?? []} />
      break
    case 'brief':
      body = <CitedMarkdown text={String(spec.markdown ?? '')} citations={citations} />
      break
    default:
      body = <pre className="overflow-auto text-xs">{JSON.stringify(spec, null, 2)}</pre>
  }
  return (
    <figure className="@container rounded-lg border border-slate-200 bg-white p-3 shadow-sm" data-testid="view-card" data-kind={view.kind}>
      <figcaption className="mb-2 flex items-center gap-2">
        <span className="font-semibold text-slate-800">{view.title || view.kind}</span>
        <span className="rounded bg-slate-100 px-1.5 text-[11px] uppercase text-slate-500">{view.kind}</span>
        {view.source_ids.length > 0 && (
          <span className="ml-auto text-[11px] text-slate-400" title={view.source_ids.join('\n')}>
            from {view.source_ids.length} source(s)
          </span>
        )}
      </figcaption>
      {view.provenance && (
        <div className="mb-2">
          <FreshnessStrip provenance={view.provenance} />
        </div>
      )}
      {body}
      {view.provenance && (
        <div className="mt-2">
          <TrustDrawer provenance={view.provenance} title={`How "${view.title || view.kind}" was calculated`} />
        </div>
      )}
    </figure>
  )
}

export function ViewCanvas({ views, citations }: { views: ViewSpec[]; citations?: Citation[] }) {
  if (!views.length)
    return <p className="text-sm text-slate-400">Charts, tables, graphs, and briefs created by a run appear here.</p>
  return (
    <div className="space-y-3">
      {views.map((view) => (
        <ViewCard key={view.id} view={view} citations={citations} />
      ))}
    </div>
  )
}
