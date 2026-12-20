import type { EgoExplorerSpec } from '../api/types'

export interface EgoNode {
  id: string
  label: string
  type: string
  summary?: string | null
}

export interface EgoEdge {
  source: string
  target: string
  relation: string
  confidence?: number
  evidence?: string[]
}

export interface EgoGraph {
  nodes: EgoNode[]
  edges: EgoEdge[]
}

export interface NeighborGroup {
  key: string
  relation: string
  direction: 'outbound' | 'inbound'
  members: { node: EgoNode; edge: EgoEdge }[]
}

/** `ego_explorer` specs are a star around the focal entity. */
export function graphFromEgoSpec(spec: EgoExplorerSpec): EgoGraph {
  const focal: EgoNode = { id: spec.focal_entity_id, label: spec.focal_name, type: spec.focal_type, summary: spec.focal_summary }
  return {
    nodes: [focal, ...spec.neighbors.map((n) => ({ id: n.entity_id, label: n.name, type: n.entity_type }))],
    edges: spec.neighbors.map((n) => ({
      source: n.direction === 'inbound' ? n.entity_id : spec.focal_entity_id,
      target: n.direction === 'inbound' ? spec.focal_entity_id : n.entity_id,
      relation: n.relation,
      confidence: n.confidence,
      evidence: n.evidence_doc_ids,
    })),
  }
}

interface FlowNode {
  id: string
  data?: { label?: unknown; type?: unknown }
}
interface FlowEdge {
  source: string
  target: string
  label?: unknown
}

/** `graph` specs carry React Flow nodes/edges; the ego view only needs ids, labels, and relations. */
export function graphFromFlow(nodes: FlowNode[], edges: FlowEdge[]): EgoGraph {
  return {
    nodes: nodes.map((n) => ({ id: n.id, label: String(n.data?.label ?? n.id), type: String(n.data?.type ?? 'entity') })),
    edges: edges.map((e) => ({ source: e.source, target: e.target, relation: String(e.label || 'related to') })),
  }
}

/** Highest-degree node (first on ties): the natural centre of a small graph. */
export function hubNode(graph: EgoGraph): string | null {
  const degree = new Map<string, number>()
  for (const e of graph.edges) {
    degree.set(e.source, (degree.get(e.source) ?? 0) + 1)
    degree.set(e.target, (degree.get(e.target) ?? 0) + 1)
  }
  let best: string | null = graph.nodes[0]?.id ?? null
  for (const n of graph.nodes) if ((degree.get(n.id) ?? 0) > (degree.get(best ?? '') ?? 0)) best = n.id
  return best
}

/** One-hop neighbours of `focal`, grouped by relation and direction (outbound first). */
export function neighborGroups(graph: EgoGraph, focal: string): NeighborGroup[] {
  const byId = new Map(graph.nodes.map((n) => [n.id, n]))
  const groups = new Map<string, NeighborGroup>()
  for (const edge of graph.edges) {
    const direction = edge.source === focal ? 'outbound' : edge.target === focal ? 'inbound' : null
    if (!direction || edge.source === edge.target) continue
    const node = byId.get(direction === 'outbound' ? edge.target : edge.source)
    if (!node) continue
    const key = `${direction}:${edge.relation}`
    const group = groups.get(key) ?? { key, relation: edge.relation, direction, members: [] }
    group.members.push({ node, edge })
    groups.set(key, group)
  }
  return [...groups.values()].sort(
    (a, b) => (a.direction === b.direction ? a.relation.localeCompare(b.relation) : a.direction === 'outbound' ? -1 : 1),
  )
}
