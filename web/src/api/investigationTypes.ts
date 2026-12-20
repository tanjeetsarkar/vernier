import type { DocumentSummary } from './types.ts'

export const ENTITY_KINDS = ['Person', 'Organization', 'Facility', 'Asset', 'Domain', 'Media', 'Event', 'Document', 'Claim'] as const
export type EntityKind = (typeof ENTITY_KINDS)[number]
export type NodeState = 'normal' | 'paywall' | 'blocked' | 'loading'
export type LayoutMode = 'layered' | 'radial' | 'grouped' | 'stress'
export type EpistemicStatus = 'verified' | 'inferred' | 'co_occurrence' | 'contradiction'

export interface EntityInput {
  schema_type: EntityKind
  primary_name: string
  identifiers?: Record<string, string>
  country?: string
  source_document_id?: string
}

export interface BoardEntity extends Omit<EntityInput, 'country' | 'source_document_id'> {
  id: string
  country: string | null
  source_document_id: string | null
  created_at: string
  updated_at: string
  thumbnail_blob_hash: string | null
}

export interface CanvasNode {
  project_id: string
  entity_id: string
  node_kind: EntityKind
  x: number
  y: number
  pinned: boolean
  collapsed: boolean
  group_id: string | null
  ui_state: NodeState
  ui_meta: {
    reason?: string
    url?: string
    clip_sha256?: string | null
    resolved_document_id?: string | null
    primary_source_pivots?: string[]
  }
}

export type CanvasPosition = Pick<CanvasNode, 'entity_id'> & Partial<Pick<CanvasNode, 'x' | 'y' | 'pinned' | 'collapsed' | 'group_id'>>

export interface EntityLink {
  id: string
  source_entity_id: string
  target_entity_id: string
  relation: string
  epistemic_status: EpistemicStatus
  start_date: string | null
  end_date: string | null
  statement_ids: string[]
  confidence: number
}

export interface LinkInput {
  source_entity_id: string
  target_entity_id: string
  relation: string
  epistemic_status: EpistemicStatus
}

export interface ResolutionJudgement {
  entity_a: string
  entity_b: string
  decision: 'POSITIVE' | 'NEGATIVE' | 'UNSURE'
  reason: string
  automatic: boolean
}

export interface CanvasView {
  nodes: CanvasNode[]
  entities: BoardEntity[]
  links: EntityLink[]
  judgements: ResolutionJudgement[]
  contested_entity_ids: string[]
  resolution_groups: Record<string, string>
  evidence_dates?: Record<string, string>
}

export interface Statement {
  id: string
  entity_id: string
  prop: string
  value: string
  source_dataset: string
  snapshot_sha256: string | null
  opinion_state: string
  first_seen: string
  confidence: number
}

export interface EvidenceCandidate {
  entity_id: string
  score: number
  reason: string
}

export interface TransformJob {
  id: string
  status: 'queued' | 'running' | 'completed' | 'failed'
  entity_id: string
  plugin_name: string
  result_count: number
  error: string | null
  result: { ui_messages: { text: string; level: string }[] } | null
  cache_hit: boolean
}

export interface EvidenceDocument extends DocumentSummary {
  content_md: string
  metadata: {
    content_type?: string
    page_count?: number
    width?: number
    height?: number
    acquisition_method?: string
  }
}

export interface ManualClipResponse {
  source: { id: string; ui_state: NodeState; clip_sha256: string }
  document: EvidenceDocument
}
