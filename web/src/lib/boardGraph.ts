import type { BoardEntity, CanvasNode, CanvasView, EntityKind, EntityLink, EpistemicStatus } from '../api/investigationTypes'

export interface ExpandNeighbor {
  id: string
  label: string
  kind: EntityKind
  relation: string
  degree: number
}

export const HUB_LIMIT = 15
const COMBO_LIMIT = 6

export function indexBoard(board: CanvasView) {
  const nodes = new Map(board.nodes.map((node) => [node.entity_id, node]))
  const entities = new Map(board.entities.filter((entity) => nodes.has(entity.id)).map((entity) => [entity.id, entity]))
  const links = board.links.filter((link) => entities.has(link.source_entity_id) && entities.has(link.target_entity_id))
  const adjacency = new Map<string, Map<string, Set<string>>>()
  function add(id: string, neighbor: string, relation: string) {
    const neighbors = adjacency.get(id) ?? new Map<string, Set<string>>()
    const relations = neighbors.get(neighbor) ?? new Set<string>()
    relations.add(relation)
    neighbors.set(neighbor, relations)
    adjacency.set(id, neighbors)
  }
  for (const { source_entity_id: source, target_entity_id: target, relation } of links) {
    if (source === target) continue
    add(source, target, relation)
    add(target, source, relation)
  }
  return { nodes, entities, links, adjacency, dates: board.evidence_dates ?? {} }
}

type BoardIndex = ReturnType<typeof indexBoard>

export function boardFocal(index: BoardIndex, preferred: string | null): string | null {
  if (preferred && index.entities.has(preferred)) return preferred
  let best: string | null = null
  for (const id of index.entities.keys()) {
    if (best === null || (index.adjacency.get(id)?.size ?? 0) > (index.adjacency.get(best)?.size ?? 0)) best = id
  }
  return best
}

export function boardScope(index: BoardIndex, focal: string | null, expanded: ReadonlySet<string>, pins: ReadonlySet<string>) {
  const ids = new Set(expanded)
  if (focal) {
    ids.add(focal)
    const neighbors = index.adjacency.get(focal)
    if (neighbors && neighbors.size <= HUB_LIMIT) for (const id of neighbors.keys()) ids.add(id)
  }
  for (const id of index.entities.keys()) {
    const node = index.nodes.get(id)
    if (!index.adjacency.has(id) || node?.pinned || pins.has(id) || node && (node.x !== 0 || node.y !== 0)) ids.add(id)
  }
  return ids
}

export function hiddenNeighbors(index: BoardIndex, scoped: ReadonlySet<string>, id: string): ExpandNeighbor[] {
  return [...(index.adjacency.get(id) ?? [])].flatMap(([other, relations]) => {
    const entity = index.entities.get(other)
    if (!entity || scoped.has(other)) return []
    return [...relations].map((relation) => ({
      id: other, label: entity.primary_name, kind: entity.schema_type, relation, degree: index.adjacency.get(other)?.size ?? 0,
    }))
  })
}

export interface BoardCombo {
  id: string
  parent: string
  kind: EntityKind
  members: string[]
}

export function boardCombos(index: BoardIndex, shown: ReadonlySet<string>, fixed: ReadonlySet<string>): BoardCombo[] {
  const groups = new Map<string, BoardCombo>()
  for (const id of shown) {
    const entity = index.entities.get(id)
    const neighbors = index.adjacency.get(id)
    if (!entity || neighbors?.size !== 1 || fixed.has(id) || index.nodes.get(id)?.ui_state !== 'normal') continue
    const parent = neighbors.keys().next().value
    if (!parent || !shown.has(parent)) continue
    const key = `board-combo:${JSON.stringify([parent, entity.schema_type])}`
    const group = groups.get(key) ?? { id: key, parent, kind: entity.schema_type, members: [] }
    group.members.push(id)
    groups.set(key, group)
  }
  return [...groups.values()].filter(({ members }) => members.length > COMBO_LIMIT)
}

export const statusStyle: Record<EpistemicStatus, { label: string; stroke: string; dash?: string }> = {
  verified: { label: 'Verified', stroke: '#047857' },
  inferred: { label: 'Inferred', stroke: '#475569', dash: '8 5' },
  co_occurrence: { label: 'Co-occurrence', stroke: '#64748b', dash: '2 5' },
  contradiction: { label: 'Conflict', stroke: '#b91c1c' },
}

export type BoardThread = {
  id: string
  source: string
  target: string
  label: string
  status: EpistemicStatus
  statements: string[]
}

const statusRank: Record<EpistemicStatus, number> = { verified: 0, co_occurrence: 1, inferred: 2, contradiction: 3 }

export function boardThreads(links: EntityLink[], shown: ReadonlySet<string>, combos: BoardCombo[], open: ReadonlySet<string>): BoardThread[] {
  const byMember = new Map<string, BoardCombo>()
  for (const combo of combos) if (!open.has(combo.id)) for (const id of combo.members) byMember.set(id, combo)
  const grouped = new Map<string, BoardThread>()
  const threads: BoardThread[] = []
  for (const link of links) {
    const { source_entity_id: source, target_entity_id: target, epistemic_status: status, statement_ids: statements } = link
    if (!shown.has(source) || !shown.has(target)) continue
    const combo = byMember.get(source) ?? byMember.get(target)
    if (!combo) {
      threads.push({ id: link.id, source, target, label: link.relation, status, statements })
      continue
    }
    const id = `${combo.id}:thread`
    const previous = grouped.get(id)
    if (previous) {
      if (statusRank[status] > statusRank[previous.status]) previous.status = status
      for (const statement of statements) if (!previous.statements.includes(statement)) previous.statements.push(statement)
    } else {
      grouped.set(id, { id, source: combo.parent, target: combo.id, label: `${combo.members.length} × ${combo.kind}`, status, statements: [...new Set(statements)] })
    }
  }
  return [...threads, ...grouped.values()]
}

export type GroupMode = 'source' | 'hypothesis' | 'jurisdiction'

export function boardGroup(index: BoardIndex, entity: BoardEntity, node: CanvasNode, mode: GroupMode) {
  if (node.group_id) return { id: `board-group:explicit:${node.group_id}`, label: index.entities.get(node.group_id)?.primary_name ?? 'Evidence group' }
  const value = mode === 'source' ? entity.source_document_id : mode === 'hypothesis' ? entity.identifiers?.hypothesis : entity.country
  if (!value) return undefined
  const label = mode === 'source' ? index.entities.get(value)?.primary_name ?? `Source ${value}` : value
  return { id: `board-group:${mode}:${value}`, label }
}

export interface BoardDateRange { start: string; end: string }

function day(value?: string | null) {
  if (!value || !/^\d{4}-\d{2}-\d{2}(?:$|T)/.test(value)) return undefined
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? undefined : value.slice(0, 10)
}

export function boardDateBins(index: BoardIndex) {
  const bins = new Map<string, number>()
  function count(date: string | undefined) {
    if (date) bins.set(date, (bins.get(date) ?? 0) + 1)
  }
  for (const id of index.entities.keys()) count(day(index.dates[id]))
  for (const link of index.links) {
    const start = day(link.start_date)
    const end = day(link.end_date)
    count(start)
    if (end !== start) count(end)
  }
  return [...bins].sort(([a], [b]) => a.localeCompare(b))
}

export function filterBoardDates(index: BoardIndex, ids: ReadonlySet<string>, range: BoardDateRange | null) {
  if (!range) return { ids, links: index.links }
  const inRange = (date: string) => range.start <= date && date <= range.end
  const endpoints = new Set<string>()
  const retained = new Set<string>()
  const links = index.links.filter((link) => {
    if (!ids.has(link.source_entity_id) || !ids.has(link.target_entity_id)) return false
    endpoints.add(link.source_entity_id)
    endpoints.add(link.target_entity_id)
    const start = day(link.start_date)
    const end = day(link.end_date)
    const boundary = start ?? end
    const inside = start && end ? start <= range.end && end >= range.start : !boundary || inRange(boundary)
    if (inside) {
      retained.add(link.source_entity_id)
      retained.add(link.target_entity_id)
    }
    return inside
  })
  const filtered = new Set([...ids].filter((id) => {
    const date = day(index.dates[id])
    return date ? inRange(date) : !endpoints.has(id) || retained.has(id)
  }))
  return { ids: filtered, links: links.filter((link) => filtered.has(link.source_entity_id) && filtered.has(link.target_entity_id)) }
}
