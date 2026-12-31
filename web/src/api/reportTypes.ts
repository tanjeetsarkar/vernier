// TypeScript mirrors for v1.1 LivingReport, Domain Ontology, and Extensions Catalog APIs.

export type BlockKind =
  | 'executive_summary'
  | 'kpi_strip'
  | 'comparison_matrix'
  | 'chart'
  | 'pros_cons'
  | 'narrative_section'
  | 'ontology_snapshot'

export type VizType =
  | 'line' | 'multi_line' | 'area' | 'stacked_area' | 'step_line'
  | 'bar' | 'grouped_bar' | 'stacked_bar' | 'horizontal_bar' | 'lollipop' | 'bullet'
  | 'treemap' | 'sunburst' | 'sankey' | 'waterfall' | 'funnel'
  | 'scatter' | 'bubble' | 'heatmap' | 'boxplot' | 'histogram'
  | 'network_graph' | 'geo_choropleth' | 'geo_point_map' | 'timeline_gantt'
  | 'kpi_sparkline_grid' | 'comparison_matrix'

export const ALL_VIZ_TYPES: readonly VizType[] = [
  'line', 'multi_line', 'area', 'stacked_area', 'step_line',
  'bar', 'grouped_bar', 'stacked_bar', 'horizontal_bar', 'lollipop', 'bullet',
  'treemap', 'sunburst', 'sankey', 'waterfall', 'funnel',
  'scatter', 'bubble', 'heatmap', 'boxplot', 'histogram',
  'network_graph', 'geo_choropleth', 'geo_point_map', 'timeline_gantt',
  'kpi_sparkline_grid', 'comparison_matrix',
] as const

export interface RichVizSpec {
  viz_id: string
  viz_type: VizType
  title: string
  subtitle?: string | null
  data: Record<string, unknown>[]
  encoding?: Record<string, unknown>
  options?: Record<string, unknown>
  backing_sql?: string | null
  snapshot_id?: string | null
  source_ids: string[]
}

export type MergePolicy = 'merge_in_place' | 'append_subpoint' | 'replace'
export type SlotStatus = 'empty' | 'populated' | 'updated'
export type DiffChangeType = 'added' | 'updated' | 'removed' | 'locked_suggestion'
export type SuggestionStatus = 'applied' | 'pending' | 'dismissed'
export type TriggerReason = 'user_run' | 'watch' | 'batch' | 'manual_edit'

export interface SectionSlot {
  slot_id: string
  title: string
  purpose: string
  order: number
  allowed_block_kinds: string[]
  preferred_viz_types: VizType[]
  merge_policy: MergePolicy
  locked: boolean
  status: SlotStatus
  summary?: string
  updated_in_version?: number
}

export interface ReportBlueprint {
  report_id: string
  project_id: string
  title: string
  pack_id: string
  version: number
  max_slots: number
  slots: SectionSlot[]
  evolution_log: Record<string, unknown>[]
  updated_at: string
}

export interface ReportBlueprintUpdateRequest {
  title?: string
  max_slots?: number
  slots: SectionSlot[]
}

export interface KpiDelta {
  label: string
  before: unknown
  after: unknown
  delta_pct: number | null
}

export interface BlockDiff {
  slot_id: string
  block_id: string
  title: string
  change_type: DiffChangeType
  before_excerpt?: string | null
  after_excerpt?: string | null
  kpi_deltas: KpiDelta[]
  new_source_ids: string[]
  proposed_payload?: Record<string, unknown> | null
  proposed_rich_viz?: RichVizSpec[]
  why_changed: string
  status: SuggestionStatus
}

export interface ReportVersionDiff {
  id: string
  report_id: string
  from_version: number
  to_version: number
  run_id?: string | null
  trigger_reason: TriggerReason
  summary: string
  block_diffs: BlockDiff[]
  created_at: string
}

export type ReportExportFormat = 'pdf' | 'docx' | 'markdown' | 'html'

export interface BlockProvenanceResponse {
  block_id: string
  slot_id?: string | null
  title: string
  source_ids: string[]
  sql_queries: string[]
  snapshots: {
    dataset_id: string
    name: string
    snapshot_id?: string | null
    blob_hash?: string | null
    row_count: number
    ingested_at?: string | null
    columns?: string[]
    sample_rows?: unknown[][]
    preview_note?: string | null
  }[]
  documents: {
    doc_id: string
    title: string
    source_uri: string
    archived_url?: string | null
    ingested_at?: string | null
    published_at?: string | null
    content_hash?: string | null
    page_count?: number | null
    page_hint?: string | null
    excerpt: string
  }[]
  rich_viz_backing: {
    viz_id: string
    viz_type: VizType
    title: string
    backing_sql?: string | null
    snapshot_id?: string | null
    source_ids: string[]
    row_count: number
  }[]
  passages?: {
    citation_index: number
    source_id: string
    source_title: string
    source_uri: string
    ingested_at?: string | null
    excerpt: string
  }[]
  version_runs?: {
    run_id: string
    version?: number | null
    prompt: string
    created_at?: string | null
    rows_analyzed?: number | null
    total_rows?: number | null
    sampled?: boolean
    filters_applied?: string[]
    uncertainty_flags?: string[]
  }[]
}

export interface ReportBlock {
  block_id: string
  kind: BlockKind
  title: string
  order: number
  slot_id?: string | null
  locked?: boolean
  payload: Record<string, unknown>
  rich_viz_specs?: RichVizSpec[]
  source_ids: string[]
  updated_in_version: number
}

export interface LivingReport {
  report_id: string
  project_id: string
  title: string
  subject: string
  pack_id: string
  version: number
  covered_facets: string[]
  blocks: ReportBlock[]
  updated_at: string
}

export interface ReportVersionSummary {
  report_id: string
  version: number
  changed_block_ids: string[]
  patch_summary: Record<string, unknown>[]
  run_id: string | null
  created_at: string
}

export interface OntologyNode {
  node_id: string
  project_id: string
  label: string
  entity_type: string
  aliases: string[]
  summary: string
  source_ids: string[]
  report_block_ids: string[]
  mention_count: number
  updated_at: string
}

export interface OntologyEdge {
  edge_id: string
  project_id: string
  source_node_id: string
  target_node_id: string
  relation: string
  evidence_quote: string
  source_id: string
  confidence: number
  created_at: string
}

export interface CrossProjectLink {
  canonical_key: string
  node_id: string
  other_project_id: string
  other_project_name: string
  label: string
  entity_type: string
}

export interface OntologySubgraphResponse {
  project_id: string
  focal_node_id: string | null
  nodes: OntologyNode[]
  edges: OntologyEdge[]
  total_nodes: number
  showing_count: number
  cross_project_links: CrossProjectLink[]
}

export interface OntologyExpandResponse {
  run_id: string
  thread_id: string
  node_id: string
  label: string
  status: string
}

export interface ResearchPack {
  pack_id: string
  name: string
  description: string
  trigger_keywords: string[]
  default_facets: string[]
  entity_types: string[]
  relation_types: string[]
  suggested_transforms: string[]
  blueprint_slots?: SectionSlot[]
  enabled: boolean
  is_builtin: boolean
}

export interface ExtensionConnector {
  id: string
  name: string
  description: string
  status: 'ready' | 'not_configured' | 'optional'
  status_label: string
  config_hint: string
}

export interface ExtensionMcpServer {
  name: string
  url: string
  allowed_tools: string[]
  discovered_tools: string[]
  enabled: boolean
}

export interface ExtensionAction {
  id: string
  name: string
  description: string
  configured: boolean
  requires_approval: boolean
  config_hint: string
}

export interface ExtensionsCatalogResponse {
  research_packs: ResearchPack[]
  connectors: ExtensionConnector[]
  mcp_servers: ExtensionMcpServer[]
  actions: ExtensionAction[]
}

export interface CustomPackCreateInput {
  pack_id?: string
  name: string
  description?: string
  trigger_keywords: string[]
  default_facets: string[]
  entity_types: string[]
  relation_types?: string[]
  suggested_transforms?: string[]
  blueprint_slots?: SectionSlot[]
  enabled?: boolean
}

export interface PackUpdateInput {
  enabled?: boolean
  name?: string
  description?: string
  trigger_keywords?: string[]
  default_facets?: string[]
  entity_types?: string[]
  blueprint_slots?: SectionSlot[]
}

export interface McpTestRequest {
  name: string
  url: string
  allowed_tools?: string[]
  timeout_seconds?: number
}

export interface McpDiscoveredTool {
  name: string
  description: string
  read_only: boolean
  allowed: boolean
}

export interface McpTestResponse {
  ok: boolean
  server: string
  tools: McpDiscoveredTool[]
  error: string | null
}

export type StageMode = 'report' | 'ontology' | 'data'

export interface ProjectSessionMessage {
  run_id: string
  thread_id: string
  prompt: string
  status: string
  final_answer: string | null
  error: string | null
  created_at: string
  updated_at: string
}

export interface ProjectSessionState {
  project_id: string
  active_thread_id: string | null
  stage_mode: StageMode
  report: LivingReport | null
  messages: ProjectSessionMessage[]
  ontology_node_count: number
}

export interface ProjectSessionStatePatch {
  active_thread_id?: string | null
  stage_mode?: StageMode
}
