import {
  Background,
  Controls,
  MarkerType,
  ReactFlow,
  type Edge,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { useEffect, useMemo, useState } from 'react'

import { api } from '../../api/client'
import type {
  OntologyEdge,
  OntologyExpandResponse,
  OntologyNode,
  OntologySubgraphResponse,
} from '../../api/reportTypes'
import { useSheet } from '../../lib/sheet'
import { OntologyNodeCard, type OntologyFlowNode } from './OntologyNodeCard'

type FilterId = 'all' | 'competitors' | 'pros_cons' | 'ecosystem'

const FILTERS: { id: FilterId; label: string; types?: string[] }[] = [
  { id: 'all', label: 'All' },
  { id: 'competitors', label: 'Competitors', types: ['Subject', 'Competitor', 'Organization'] },
  { id: 'pros_cons', label: 'Pros & Cons', types: ['Subject', 'Strength', 'Risk'] },
  {
    id: 'ecosystem',
    label: 'Ecosystem',
    types: ['Subject', 'Feature', 'Ingredient', 'Product', 'Attribute', 'Metric', 'Person'],
  },
]

const RING1_TYPES = new Set(['competitor', 'organization', 'feature', 'ingredient', 'product'])
const NODE_TYPES = { ontology: OntologyNodeCard }

function layoutConcentric(
  nodes: OntologyNode[],
  edges: OntologyEdge[],
  focalId: string | null,
): { flowNodes: OntologyFlowNode[]; flowEdges: Edge[] } {
  const capped = nodes.slice(0, 25)
  const effectiveFocal =
    capped.find((n) => n.node_id === focalId) ??
    capped.find((n) => n.entity_type.toLowerCase() === 'subject') ??
    capped[0]
  if (!effectiveFocal) return { flowNodes: [], flowEdges: [] }

  const ring1: OntologyNode[] = []
  const ring2: OntologyNode[] = []
  for (const n of capped) {
    if (n.node_id === effectiveFocal.node_id) continue
    if (RING1_TYPES.has(n.entity_type.toLowerCase())) ring1.push(n)
    else ring2.push(n)
  }

  const placeRing = (items: OntologyNode[], radius: number, startAngle = -Math.PI / 2): OntologyFlowNode[] =>
    items.map((node, i) => {
      const angle = startAngle + (2 * Math.PI * i) / Math.max(1, items.length)
      return {
        id: node.node_id,
        type: 'ontology',
        position: { x: Math.round(radius * Math.cos(angle)), y: Math.round(radius * Math.sin(angle)) },
        data: {
          label: node.label,
          entityType: node.entity_type,
          mentionCount: node.mention_count,
          isFocal: false,
        },
      }
    })

  const flowNodes: OntologyFlowNode[] = [
    {
      id: effectiveFocal.node_id,
      type: 'ontology',
      position: { x: 0, y: 0 },
      data: {
        label: effectiveFocal.label,
        entityType: effectiveFocal.entity_type,
        mentionCount: effectiveFocal.mention_count,
        isFocal: true,
      },
    },
    ...placeRing(ring1, 240),
    ...placeRing(ring2, 420, -Math.PI / 2 + Math.PI / Math.max(2, ring2.length)),
  ]

  const visibleIds = new Set(capped.map((n) => n.node_id))
  const flowEdges: Edge[] = edges
    .filter((e) => visibleIds.has(e.source_node_id) && visibleIds.has(e.target_node_id))
    .map((e) => ({
      id: e.edge_id,
      source: e.source_node_id,
      target: e.target_node_id,
      label: e.relation,
      markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14 },
      style: { stroke: 'var(--color-border-strong)', strokeWidth: 1.5 },
      labelStyle: {
        fontFamily: 'var(--font-mono)',
        fontSize: 10,
        fill: 'var(--color-ink-muted)',
      },
      labelBgStyle: {
        fill: 'var(--color-canvas)',
        fillOpacity: 0.92,
      },
      labelBgPadding: [4, 2],
      labelBgBorderRadius: 6,
    }))

  return { flowNodes, flowEdges }
}

function OntologyInspector({
  node,
  edges,
  nodesById,
  projectId,
  onExpanded,
}: {
  node: OntologyNode
  edges: OntologyEdge[]
  nodesById: Map<string, OntologyNode>
  projectId: string
  onExpanded: (res: OntologyExpandResponse) => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const outgoing = edges.filter((e) => e.source_node_id === node.node_id)
  const incoming = edges.filter((e) => e.target_node_id === node.node_id)

  const expand = async () => {
    setBusy(true)
    setError(null)
    try {
      const res = await api.expandOntologyNode(projectId, node.node_id)
      onExpanded(res)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-4 text-sm" data-testid="ontology-inspector">
      <div>
        <span className="rounded-[var(--radius-pill)] bg-surface-subtle px-2 py-0.5 font-mono text-[11px] font-medium text-ink-muted uppercase">
          {node.entity_type}
        </span>
        {node.summary && <p className="mt-2 text-ink">{node.summary}</p>}
        {node.aliases.length > 0 && (
          <p className="mt-1 text-xs text-ink-subtle">Aliases: {node.aliases.join(', ')}</p>
        )}
      </div>

      <button
        type="button"
        disabled={busy}
        data-testid="ontology-expand-button"
        onClick={() => void expand()}
        className="w-full rounded-[var(--radius-control)] bg-brand px-3 py-2 text-sm font-medium text-white hover:bg-brand-hover disabled:opacity-50"
      >
        {busy ? 'Starting deep research…' : `Research deeper on "${node.label}"`}
      </button>
      {error && <p className="text-xs text-danger">{error}</p>}

      {outgoing.length > 0 && (
        <section className="space-y-2">
          <h4 className="text-xs font-semibold tracking-wide text-ink-subtle uppercase">Outgoing</h4>
          {outgoing.map((e) => (
            <div key={e.edge_id} className="rounded-[var(--radius-control)] border border-border bg-surface-subtle/50 p-2.5 text-xs">
              <div className="font-medium text-ink">
                <span className="font-mono text-[10px] text-brand">{e.relation}</span> →{' '}
                {nodesById.get(e.target_node_id)?.label ?? e.target_node_id}
              </div>
              {e.evidence_quote && (
                <blockquote className="mt-1 border-l-2 border-border-strong pl-2 text-ink-muted">
                  “{e.evidence_quote}”
                </blockquote>
              )}
              <div className="mt-1 text-[10px] text-ink-subtle">Source: {e.source_id}</div>
            </div>
          ))}
        </section>
      )}

      {incoming.length > 0 && (
        <section className="space-y-2">
          <h4 className="text-xs font-semibold tracking-wide text-ink-subtle uppercase">Incoming</h4>
          {incoming.map((e) => (
            <div key={e.edge_id} className="rounded-[var(--radius-control)] border border-border bg-surface-subtle/50 p-2.5 text-xs">
              <div className="font-medium text-ink">
                {nodesById.get(e.source_node_id)?.label ?? e.source_node_id} →{' '}
                <span className="font-mono text-[10px] text-brand">{e.relation}</span>
              </div>
              {e.evidence_quote && (
                <blockquote className="mt-1 border-l-2 border-border-strong pl-2 text-ink-muted">
                  “{e.evidence_quote}”
                </blockquote>
              )}
              <div className="mt-1 text-[10px] text-ink-subtle">Source: {e.source_id}</div>
            </div>
          ))}
        </section>
      )}

      <p className="text-[11px] text-ink-subtle">
        Mentions: {node.mention_count} · Sources: {node.source_ids.length}
      </p>
    </div>
  )
}

/**
 * Focal radial ontology explorer (M9.2):
 * - Max 25 typed nodes in 3 concentric rings (no raw document/snippet hairballs).
 * - Labeled directed edges + filter pills + optional Cross-Topic bridging.
 * - Clicking a node opens inspector with evidence quotes & "Research deeper" trigger.
 */
export function OntologyCanvas({
  projectId,
  refreshKey,
  onRunStarted,
  onOpenEvidenceBoard,
}: {
  projectId: string
  refreshKey: number
  onRunStarted: (res: OntologyExpandResponse) => void
  onOpenEvidenceBoard?: () => void
}) {
  const [filter, setFilter] = useState<FilterId>('all')
  const [crossTopic, setCrossTopic] = useState(false)
  const [data, setData] = useState<OntologySubgraphResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const sheet = useSheet()

  useEffect(() => {
    let live = true
    const types = FILTERS.find((f) => f.id === filter)?.types
    api
      .projectOntology(projectId, {
        limit: 25,
        types,
        includeCrossProject: crossTopic,
      })
      .then(
        (res) => {
          if (live) {
            setData(res)
            setError(null)
          }
        },
        (e: unknown) => {
          if (live) setError(e instanceof Error ? e.message : String(e))
        },
      )
    return () => {
      live = false
    }
  }, [projectId, filter, crossTopic, refreshKey])

  const nodesById = useMemo(
    () => new Map((data?.nodes ?? []).map((n) => [n.node_id, n])),
    [data],
  )
  const { flowNodes, flowEdges } = useMemo(
    () => layoutConcentric(data?.nodes ?? [], data?.edges ?? [], data?.focal_node_id ?? null),
    [data],
  )

  const openNode = (nodeId: string) => {
    const node = nodesById.get(nodeId)
    if (!node) return
    sheet.open(
      node.label,
      <OntologyInspector
        node={node}
        edges={data?.edges ?? []}
        nodesById={nodesById}
        projectId={projectId}
        onExpanded={(res) => {
          sheet.close()
          onRunStarted(res)
        }}
      />,
    )
  }

  return (
    <div className="relative flex h-full min-h-[420px] flex-col overflow-hidden rounded-[var(--radius-card)] border border-border bg-canvas" data-testid="ontology-canvas">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border bg-surface px-3 py-2">
        {FILTERS.map((item) => (
          <button
            key={item.id}
            type="button"
            data-testid={`ontology-filter-${item.id}`}
            onClick={() => setFilter(item.id)}
            className={`rounded-[var(--radius-pill)] border px-2.5 py-1 text-xs font-medium transition-colors ${
              filter === item.id
                ? 'border-brand bg-brand-soft text-brand'
                : 'border-border bg-surface text-ink-muted hover:text-ink'
            }`}
          >
            {item.label}
          </button>
        ))}
        <button
          type="button"
          data-testid="ontology-filter-cross-topic"
          aria-pressed={crossTopic}
          onClick={() => setCrossTopic((v) => !v)}
          className={`rounded-[var(--radius-pill)] border px-2.5 py-1 text-xs font-medium transition-colors ${
            crossTopic
              ? 'border-accent bg-accent-soft text-accent'
              : 'border-border bg-surface text-ink-muted hover:text-ink'
          }`}
        >
          Cross-Topic
        </button>

        <div className="ml-auto flex items-center gap-2 text-xs">
          {data && data.total_nodes > data.showing_count && (
            <span className="rounded-[var(--radius-pill)] bg-surface-subtle px-2 py-0.5 font-mono text-[11px] text-ink-muted" data-testid="ontology-cap-pill">
              Showing top {data.showing_count} of {data.total_nodes} entities
            </span>
          )}
          {onOpenEvidenceBoard && (
            <button
              type="button"
              onClick={onOpenEvidenceBoard}
              className="rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1 text-xs font-medium text-ink-muted hover:border-brand hover:text-brand"
            >
              Evidence Board
            </button>
          )}
        </div>
      </div>

      {crossTopic && data && data.cross_project_links.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 border-b border-border bg-accent-soft/40 px-3 py-1.5 text-[11px] text-accent" data-testid="cross-topic-strip">
          <span className="font-semibold">Shared across projects:</span>
          {data.cross_project_links.map((link) => (
            <span
              key={`${link.other_project_id}:${link.node_id}`}
              className="rounded-[var(--radius-pill)] border border-accent/30 bg-surface px-2 py-0.5 text-ink"
            >
              {link.label} · {link.other_project_name}
            </span>
          ))}
        </div>
      )}

      <div className="min-h-0 flex-1">
        {error ? (
          <div className="flex h-full items-center justify-center p-6 text-sm text-danger">{error}</div>
        ) : flowNodes.length === 0 ? (
          <div className="flex h-full flex-col items-center justify-center p-8 text-center">
            <p className="text-sm font-medium text-ink">No ontology entities yet</p>
            <p className="mt-1 text-xs text-ink-muted">
              Entities and semantic relationships appear automatically as you research topics with a live LLM.
            </p>
          </div>
        ) : (
          <ReactFlow
            nodes={flowNodes}
            edges={flowEdges}
            nodeTypes={NODE_TYPES}
            fitView
            fitViewOptions={{ padding: 0.25 }}
            onNodeClick={(_e, node) => openNode(node.id)}
          >
            <Background color="var(--color-border)" gap={24} />
            <Controls showInteractive={false} />
          </ReactFlow>
        )}
      </div>
    </div>
  )
}
