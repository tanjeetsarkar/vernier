import type { Edge, Node } from '@xyflow/react'

import type {
  AnomalyCardSpec,
  CardListSpec,
  Citation,
  ComparisonMatrixSpec,
  EgoExplorerSpec,
  KpiItem,
  ViewSpec,
} from '../api/types'
import { graphFromEgoSpec } from '../lib/egoGraph'
import { CitedMarkdown } from './CitedMarkdown'
import { FreshnessStrip } from './FreshnessStrip'
import { TrustDrawer } from './TrustDrawer'
import { AnomalyCardView } from './views/AnomalyCardView'
import { CardListView } from './views/CardListView'
import { ChartView } from './views/ChartView'
import { ComparisonMatrixView } from './views/ComparisonMatrixView'
import { EgoExplorerView } from './views/EgoExplorerView'
import { GraphView } from './views/GraphView'
import { KpiStripView } from './views/KpiStripView'
import { TableView } from './views/TableView'

/** Dispatches each backend `ViewSpec` to its renderer with a single-line trust footer. */
export function ViewCard({
  view,
  citations,
  onAsk,
  onPinWatch,
}: {
  view: ViewSpec
  citations?: Citation[]
  onAsk?: (prompt: string) => void
  onPinWatch?: () => void
}) {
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
    case 'card_list':
      body = <CardListView spec={spec as unknown as CardListSpec} />
      break
    case 'ego_explorer': {
      const ego = spec as unknown as EgoExplorerSpec
      body = <EgoExplorerView graph={graphFromEgoSpec(ego)} focal={ego.focal_entity_id} />
      break
    }
    case 'anomaly_card':
      body = <AnomalyCardView spec={spec as unknown as AnomalyCardSpec} onAsk={onAsk} />
      break
    case 'comparison_matrix':
      body = <ComparisonMatrixView spec={spec as unknown as ComparisonMatrixSpec} />
      break
    case 'brief':
      body = <CitedMarkdown text={String(spec.markdown ?? '')} citations={citations} />
      break
    default:
      body = <pre className="overflow-auto font-mono text-xs text-ink-muted">{JSON.stringify(spec, null, 2)}</pre>
  }
  return (
    <figure
      className="@container min-w-0 rounded-[var(--radius-card)] border border-border bg-surface p-4 max-md:p-3"
      data-testid="view-card"
      data-kind={view.kind}
    >
      <figcaption className="mb-3 flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="min-w-0 text-sm font-semibold break-words text-ink">{view.title || view.kind}</span>
        <span className="rounded bg-surface-subtle px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide text-ink-subtle">
          {view.kind}
        </span>
      </figcaption>
      {body}
      <footer className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-border pt-2">
        <div className="min-w-0 flex-1">
          {view.provenance ? (
            <FreshnessStrip provenance={view.provenance} />
          ) : (
            <span className="text-[11px] text-ink-subtle">
              Source: {view.source_ids.length} source(s)
            </span>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-3">
          {view.provenance && (
            <TrustDrawer
              provenance={view.provenance}
              title={`Verify "${view.title || view.kind}"`}
              label="Inspect SQL / Citations"
            />
          )}
          {onPinWatch && (
            <button
              type="button"
              onClick={onPinWatch}
              className="text-[11px] font-medium text-ink-subtle hover:text-brand"
            >
              Pin / Watch
            </button>
          )}
        </div>
      </footer>
    </figure>
  )
}

export function ViewCanvas({
  views,
  citations,
  onAsk,
}: {
  views: ViewSpec[]
  citations?: Citation[]
  onAsk?: (prompt: string) => void
}) {
  if (!views.length) {
    return (
      <p className="text-sm text-ink-subtle">
        Charts, tables, graphs, and briefs created by a run appear here.
      </p>
    )
  }
  return (
    <div className="space-y-3">
      {views.map((view) => (
        <ViewCard key={view.id} view={view} citations={citations} onAsk={onAsk} />
      ))}
    </div>
  )
}
