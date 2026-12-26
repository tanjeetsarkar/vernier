// TypeScript mirrors for v1.1 LivingReport, Domain Ontology, and Extensions Catalog APIs.

export type BlockKind =
  | 'executive_summary'
  | 'kpi_strip'
  | 'comparison_matrix'
  | 'chart'
  | 'pros_cons'
  | 'narrative_section'
  | 'ontology_snapshot'

export interface ReportBlock {
  block_id: string
  kind: BlockKind
  title: string
  order: number
  payload: Record<string, unknown>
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
  enabled?: boolean
}

export interface PackUpdateInput {
  enabled?: boolean
  name?: string
  description?: string
  trigger_keywords?: string[]
  default_facets?: string[]
  entity_types?: string[]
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
