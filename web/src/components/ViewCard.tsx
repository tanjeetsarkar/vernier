import type {
  AnomalyCardSpec,
  CardListSpec,
  Citation,
  ComparisonMatrixSpec,
  EgoExplorerSpec,
  KpiItem,
  ViewSpec,
} from '../api/types'
import { CitedMarkdown } from './CitedMarkdown'
import { FreshnessStrip } from './FreshnessStrip'
import { TrustDrawer } from './TrustDrawer'
import { AnomalyCardView } from './views/AnomalyCardView'
import { CardListView } from './views/CardListView'
import { ChartView } from './views/ChartView'
import { ComparisonMatrixView } from './views/ComparisonMatrixView'
import { KpiStripView } from './views/KpiStripView'
import { TableView } from './views/TableView'

interface SummaryNode {
  id?: string
  data?: { label?: string; type?: string }
  label?: string
}

interface SummaryEdge {
  source?: string
  target?: string
  label?: string
}

function GraphSummaryList({ nodes, edges }: { nodes: SummaryNode[]; edges: SummaryEdge[] }) {
  const labels = new Map<string, string>()
  for (const n of nodes) {
    if (n.id) labels.set(n.id, String(n.data?.label ?? n.label ?? n.id))
  }
  return (
    <div className="space-y-3 text-xs" data-testid="graph-summary">
      <div className="flex flex-wrap gap-1.5">
        {nodes.map((node, idx) => (
          <span
            key={node.id ?? idx}
            className="inline-flex items-center gap-1 rounded-[var(--radius-pill)] border border-border bg-surface-subtle px-2.5 py-0.5 text-ink"
          >
            {node.data?.type && (
              <span className="font-mono text-[10px] text-ink-muted uppercase">{node.data.type}</span>
            )}
            <span className="font-medium">{String(node.data?.label ?? node.label ?? node.id ?? 'Node')}</span>
          </span>
        ))}
      </div>
      {edges.length > 0 && (
        <ul className="space-y-1 text-ink-muted">
          {edges.slice(0, 12).map((edge, idx) => (
            <li key={idx} className="font-mono text-[11px]">
              {labels.get(edge.source ?? '') ?? edge.source} →{' '}
              <span className="text-brand">{edge.label ?? 'related_to'}</span> →{' '}
              {labels.get(edge.target ?? '') ?? edge.target}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function EgoSummaryList({ spec }: { spec: EgoExplorerSpec }) {
  return (
    <div className="space-y-2 text-xs" data-testid="ego-summary">
      <div className="flex flex-wrap items-center gap-2">
        <span className="rounded-[var(--radius-pill)] bg-brand-soft px-2.5 py-0.5 font-mono text-[10px] font-semibold text-brand uppercase">
          {spec.focal_type}
        </span>
        <span className="font-semibold text-ink">{spec.focal_name}</span>
      </div>
      {spec.focal_summary && <p className="text-ink-muted">{spec.focal_summary}</p>}
      <div className="flex flex-wrap gap-1.5">
        {spec.neighbors.map((n) => (
          <span
            key={`${n.direction}:${n.entity_id}:${n.relation}`}
            className="inline-flex items-center gap-1 rounded-[var(--radius-pill)] border border-border bg-surface-subtle px-2 py-0.5 text-[11px] text-ink"
          >
            <span className="font-mono text-[10px] text-ink-muted">
              {n.direction === 'outbound' ? `${n.relation} →` : `← ${n.relation}`}
            </span>
            <span className="font-medium">{n.name}</span>
          </span>
        ))}
      </div>
    </div>
  )
}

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
      body = (
        <GraphSummaryList
          nodes={Array.isArray(spec.nodes) ? (spec.nodes as SummaryNode[]) : []}
          edges={Array.isArray(spec.edges) ? (spec.edges as SummaryEdge[]) : []}
        />
      )
      break
    case 'kpi_strip':
      body = <KpiStripView items={(spec.items as KpiItem[] | undefined) ?? []} />
      break
    case 'card_list':
      body = <CardListView spec={spec as unknown as CardListSpec} />
      break
    case 'ego_explorer':
      body = <EgoSummaryList spec={spec as unknown as EgoExplorerSpec} />
      break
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
