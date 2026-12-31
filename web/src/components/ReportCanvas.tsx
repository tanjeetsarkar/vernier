import type { LivingReport, ReportBlock } from '../api/reportTypes'
import type { Citation, ComparisonMatrixSpec, ExecutionProvenance, KpiItem, ViewSpec } from '../api/types'
import { useSheet } from '../lib/sheet'
import { CitedMarkdown } from './CitedMarkdown'
import { FreshnessStrip } from './FreshnessStrip'
import { TrustDetails } from './TrustDrawer'
import { VerifyClaimDrawer } from './VerifyClaimDrawer'
import { ViewCard } from './ViewCard'
import { ChartView } from './views/ChartView'
import { ComparisonMatrixView } from './views/ComparisonMatrixView'
import { KpiStripView } from './views/KpiStripView'
import { ProsConsCard, type ProsConsEntry } from './views/ProsConsCard'
import { RichChartRenderer } from './views/RichChartRenderer'

interface Props {
  projectId?: string
  report: LivingReport | null
  loading: boolean
  highlightedBlockIds: ReadonlySet<string>
  onDismissHighlight: (blockId: string) => void
  runViews: ViewSpec[]
  citations?: Citation[]
  provenance: ExecutionProvenance | null
  statusPill: string | null
  onAsk: (prompt: string) => void
  onOpenOntology: () => void
  onPinWatch?: () => void
  pendingSuggestionSlots?: ReadonlySet<string>
  onOpenDiff?: () => void
}

function chartOption(payload: Record<string, unknown>): Record<string, unknown> {
  if (Array.isArray(payload.series) && (payload.xAxis || payload.yAxis || !payload.categories)) {
    return payload
  }
  const categories = Array.isArray(payload.categories) ? payload.categories : []
  const rawSeries = Array.isArray(payload.series) ? (payload.series as { name?: string; values?: unknown[] }[]) : []
  return {
    xAxis: { type: 'category', data: categories },
    yAxis: { type: 'value' },
    series: rawSeries.map((s) => ({
      name: s.name ?? 'Series',
      type: payload.chart_type === 'line' ? 'line' : 'bar',
      data: Array.isArray(s.values) ? s.values : [],
    })),
  }
}

/**
 * Editorial multi-block Living Report canvas (M9.1):
 * - Renders all 7 BlockKinds in a responsive 12-column grid using Vernier tokens.
 * - Highlights patched blocks with a brass `Updated in vN` badge.
 * - Displays any unembedded active-run ViewSpecs below the report for full desktop/mobile continuity.
 */
export function ReportCanvas({
  projectId,
  report,
  loading,
  highlightedBlockIds,
  onDismissHighlight,
  runViews,
  citations,
  provenance,
  statusPill,
  onAsk,
  onOpenOntology,
  onPinWatch,
  pendingSuggestionSlots,
  onOpenDiff,
}: Props) {
  const sheet = useSheet()

  if (!report) {
    if (runViews.length > 0) {
      return (
        <div className="space-y-4" data-testid="report-canvas-fallback">
          {runViews.map((view) => (
            <ViewCard
              key={view.id}
              view={view}
              citations={citations}
              onAsk={onAsk}
              onPinWatch={onPinWatch}
            />
          ))}
        </div>
      )
    }
    return (
      <div
        className="flex min-h-48 flex-col items-center justify-center rounded-[var(--radius-card)] border border-dashed border-border-strong bg-surface p-8 text-center"
        data-testid="report-canvas-empty"
      >
        <p className="text-sm font-medium text-ink">
          {loading ? 'Loading brief…' : (statusPill ?? 'Living Brief will appear here')}
        </p>
        <p className="mt-1 text-xs text-ink-muted">
          Completed runs assemble a coordinated multi-block Living Brief and update sections in place on follow-ups.
        </p>
      </div>
    )
  }

  const blocks = [...report.blocks].sort((a, b) => a.order - b.order)
  const chartCount = blocks.filter((b) => b.kind === 'chart').length
  const embeddedKinds = new Set<string>(blocks.map((b) => b.kind))
  const extraViews = runViews.filter(
    (v) => v.kind !== 'brief' && !embeddedKinds.has(v.kind),
  )

  const openVerify = (block: ReportBlock) => {
    if (projectId) {
      sheet.open(
        `Verify "${block.title}"`,
        <VerifyClaimDrawer
          projectId={projectId}
          blockId={block.block_id}
          blockTitle={block.title}
          fallbackProvenance={provenance}
        />,
      )
      return
    }
    if (!provenance) return
    const filtered =
      block.source_ids.length > 0
        ? {
            ...provenance,
            passages: provenance.passages.filter((p) => block.source_ids.includes(p.source_id)),
          }
        : provenance
    sheet.open(`Verify "${block.title}"`, <TrustDetails provenance={filtered} />)
  }

  const colSpan = (block: ReportBlock): string => {
    if (block.kind === 'chart') return chartCount > 1 ? 'col-span-12 lg:col-span-6' : 'col-span-12'
    if (block.kind === 'ontology_snapshot') return 'col-span-12 lg:col-span-6'
    return 'col-span-12'
  }

  const renderBody = (block: ReportBlock) => {
    const p = block.payload
    switch (block.kind) {
      case 'executive_summary':
      case 'narrative_section':
        return (
          <div className="text-sm leading-relaxed text-ink">
            <CitedMarkdown
              text={String(p.markdown ?? p.summary ?? p.text ?? '')}
              citations={citations}
            />
          </div>
        )
      case 'kpi_strip': {
        const rawItems = Array.isArray(p.items) ? (p.items as Partial<KpiItem>[]) : []
        const items: KpiItem[] = rawItems.map((item) => ({
          label: String(item.label ?? ''),
          value: String(item.value ?? '—'),
          raw_value: item.raw_value ?? null,
          delta_label: item.delta_label ?? null,
          status: item.status ?? 'neutral',
          sparkline: Array.isArray(item.sparkline) ? item.sparkline : [],
          meaning: item.meaning ?? null,
        }))
        return <KpiStripView items={items} />
      }
      case 'comparison_matrix':
        return <ComparisonMatrixView spec={p as unknown as ComparisonMatrixSpec} />
      case 'chart':
        return <ChartView option={chartOption(p)} />
      case 'pros_cons':
        return (
          <ProsConsCard
            pros={(p.pros ?? p.strengths ?? []) as ProsConsEntry[]}
            cons={(p.cons ?? p.risks ?? []) as ProsConsEntry[]}
            citations={citations}
          />
        )
      case 'ontology_snapshot': {
        const nodes = Array.isArray(p.nodes)
          ? (p.nodes as { label?: string; entity_type?: string }[]).slice(0, 6)
          : []
        return (
          <div className="flex min-h-[160px] flex-col justify-between gap-3">
            <div className="flex flex-wrap gap-2">
              {nodes.length === 0 ? (
                <p className="text-xs text-ink-subtle">Explore extracted entities in the Ontology view.</p>
              ) : (
                nodes.map((node, i) => (
                  <span
                    key={`${node.label ?? i}-${i}`}
                    className="inline-flex items-center gap-1.5 rounded-[var(--radius-pill)] border border-border-strong bg-surface-subtle px-2.5 py-1 text-xs text-ink"
                  >
                    <span className="font-mono text-[10px] text-ink-muted uppercase">
                      {node.entity_type ?? 'Entity'}
                    </span>
                    <span className="font-medium">{node.label}</span>
                  </span>
                ))
              )}
            </div>
            <div>
              <button
                type="button"
                onClick={onOpenOntology}
                className="rounded-[var(--radius-control)] border border-border bg-surface-subtle px-3 py-1.5 text-xs font-medium text-brand hover:border-brand"
              >
                Open Connections →
              </button>
            </div>
          </div>
        )
      }
      default:
        return (
          <pre className="overflow-auto font-mono text-xs text-ink-muted">
            {JSON.stringify(p, null, 2)}
          </pre>
        )
    }
  }

  return (
    <div className="space-y-4" data-testid="report-canvas">
      <header className="flex flex-wrap items-baseline justify-between gap-2 border-b border-border pb-2.5">
        <div className="min-w-0">
          <h2 className="truncate text-base font-semibold text-ink">{report.title}</h2>
          <p className="text-xs text-ink-muted">
            {report.subject} · <span className="font-mono">{report.pack_id}</span>
            {report.covered_facets.length > 0 && ` · ${report.covered_facets.length} facets covered`}
          </p>
        </div>
        <span
          className="rounded-[var(--radius-pill)] bg-surface-subtle px-2.5 py-0.5 font-mono text-xs font-medium text-ink-muted"
          data-testid="report-version-label"
        >
          v{report.version}
        </span>
      </header>

      <div className="grid grid-cols-12 gap-4">
        {blocks.map((block, idx) => {
          const highlighted = highlightedBlockIds.has(block.block_id)
          const isViewKind =
            block.kind === 'chart' ||
            block.kind === 'kpi_strip' ||
            block.kind === 'comparison_matrix'
          return (
            <article
              key={block.block_id}
              data-testid={isViewKind ? 'view-card' : 'report-block'}
              data-kind={block.kind}
              data-block-id={block.block_id}
              style={{ animationDelay: `${Math.min(idx * 40, 240)}ms` }}
              className={`${colSpan(block)} @container min-w-0 rounded-[var(--radius-card)] border bg-surface p-4 max-md:p-3 ${
                highlighted ? 'v-block-updated border-accent' : 'v-block-enter border-border'
              }`}
            >
              <div className="mb-3 flex flex-wrap items-center gap-2">
                <h3 className="min-w-0 text-sm font-semibold text-ink">{block.title}</h3>
                {block.locked && (
                  <span
                    data-testid="locked-block-badge"
                    className="rounded-[var(--radius-pill)] border border-accent/40 bg-accent-soft/50 px-2 py-0.5 text-[10px] font-medium text-accent"
                  >
                    Locked
                  </span>
                )}
                {pendingSuggestionSlots?.has(block.slot_id ?? block.block_id) && (
                  <button
                    type="button"
                    data-testid="pending-suggestion-banner"
                    onClick={onOpenDiff}
                    className="rounded-[var(--radius-pill)] bg-brand-soft px-2 py-0.5 text-[10px] font-medium text-brand hover:underline"
                  >
                    Staged suggestion ready →
                  </button>
                )}
                {highlighted && (
                  <button
                    type="button"
                    data-testid="updated-version-badge"
                    onClick={() => onDismissHighlight(block.block_id)}
                    title="Dismiss highlight"
                    className="rounded-[var(--radius-pill)] bg-accent-soft px-2 py-0.5 text-[11px] font-medium text-accent"
                  >
                    Updated in v{block.updated_in_version}
                  </button>
                )}
              </div>

              {(() => {
                const specs = block.rich_viz_specs ?? []
                const visibleSpecs =
                  block.kind === 'kpi_strip'
                    ? specs.filter((rv) => rv.viz_type !== 'kpi_sparkline_grid')
                    : block.kind === 'comparison_matrix'
                      ? specs.filter((rv) => rv.viz_type !== 'comparison_matrix')
                      : specs
                if (visibleSpecs.length > 0 && block.kind !== 'chart') {
                  return (
                    <div className="space-y-3">
                      {renderBody(block)}
                      <div className={`grid grid-cols-1 gap-3 ${visibleSpecs.length > 1 ? 'lg:grid-cols-2' : ''}`}>
                        {visibleSpecs.map((rv) => (
                          <RichChartRenderer key={rv.viz_id} spec={rv} />
                        ))}
                      </div>
                    </div>
                  )
                }
                if (block.kind === 'chart' && visibleSpecs.length > 0) {
                  return (
                    <div className={`grid grid-cols-1 gap-3 ${visibleSpecs.length > 1 ? 'lg:grid-cols-2' : ''}`}>
                      {visibleSpecs.map((rv) => (
                        <RichChartRenderer key={rv.viz_id} spec={rv} />
                      ))}
                    </div>
                  )
                }
                return renderBody(block)
              })()}

              <footer className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-border pt-2 text-[11px] text-ink-subtle">
                <div className="flex min-w-0 flex-wrap items-center gap-2">
                  {isViewKind && provenance ? (
                    <FreshnessStrip provenance={provenance} />
                  ) : (
                    <span>Sources: {block.source_ids.length}</span>
                  )}
                  {(projectId || provenance) && (
                    <>
                      <span>·</span>
                      <button
                        type="button"
                        data-testid={`verify-block-${block.block_id}`}
                        onClick={() => openVerify(block)}
                        className="font-medium text-brand hover:underline"
                      >
                        Verify
                      </button>
                    </>
                  )}
                </div>
                <button
                  type="button"
                  onClick={() =>
                    onAsk(`Update the "${block.title}" section of this report with more detail.`)
                  }
                  className="font-medium text-ink-muted hover:text-brand"
                >
                  Ask about this
                </button>
              </footer>
            </article>
          )
        })}
      </div>

      {extraViews.length > 0 && (
        <section className="space-y-3 pt-2" data-testid="report-extra-views">
          <h3 className="text-xs font-semibold tracking-wide text-ink-subtle uppercase">
            Additional Run Visuals
          </h3>
          <div className="space-y-4">
            {extraViews.map((view) => (
              <ViewCard
                key={view.id}
                view={view}
                citations={citations}
                onAsk={onAsk}
                onPinWatch={onPinWatch}
              />
            ))}
          </div>
        </section>
      )}
    </div>
  )
}
