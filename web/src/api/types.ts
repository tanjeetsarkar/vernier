// TypeScript mirrors of the backend's public Pydantic models (src/omni_bi/models.py).
// Keep field names identical; the backend is the source of truth.

export const DEFAULT_PROJECT_ID = 'prj_default'

export type ProjectStatus = 'active' | 'archived'

export interface ProjectSummary {
  id: string
  name: string
  name_source: 'default' | 'auto_derived' | 'user_renamed'
  name_locked: boolean
  goal_summary: string
  domain_tags: string[]
  include_global_knowledge: boolean
  status: ProjectStatus
  created_at: string
  updated_at: string
  source_count: number
  run_count: number
  decision_count: number
}

export interface ProjectPatch {
  name?: string
  goal_summary?: string
  include_global_knowledge?: boolean
  status?: ProjectStatus
}

export type RunStatus =
  | 'queued'
  | 'running'
  | 'awaiting_approval'
  | 'completed'
  | 'failed'
  | 'cancelled'

export const TERMINAL_STATUSES: ReadonlySet<RunStatus> = new Set(['completed', 'failed', 'cancelled'])

export interface ColumnProfile {
  name: string
  dtype: string
  null_pct: number
  distinct_count: number
  min: string | null
  max: string | null
  sample_values: unknown[]
}

export interface Dataset {
  id: string
  name: string
  source_plugin: string
  source_uri: string
  row_count: number
  columns: ColumnProfile[]
  ingested_at: string
}

export interface DocumentSummary {
  id: string
  source_plugin: string
  source_uri: string
  title: string
  published_at: string | null
  ingested_at: string
}

export interface IngestResponse {
  plugin: string
  documents: DocumentSummary[]
  datasets: Dataset[]
  skipped_duplicates: number
  warnings: string[]
  digests: SourceDigest[]
}

export interface Thread {
  id: string
  project_id: string
  title: string
  created_at: string
  updated_at: string
}

export interface Run {
  id: string
  thread_id: string
  project_id: string
  prompt: string
  status: RunStatus
  steps_used: number
  tokens_used: number
  tool_calls_used: number
  active_ms: number
  final_answer: string | null
  error: string | null
  created_at: string
  updated_at: string
}

export type EventType =
  | 'run_started'
  | 'sources_planned'
  | 'step_started'
  | 'step_completed'
  | 'thinking'
  | 'tool_call'
  | 'tool_result'
  | 'data_organized'
  | 'research_plan_ready'
  | 'facet_completed'
  | 'ontology_updated'
  | 'report_patched'
  | 'view_spec'
  | 'view_created'
  | 'approval_required'
  | 'approval_resolved'
  | 'run_resumed'
  | 'decision_created'
  | 'decision_outcome_recorded'
  | 'run_endorsed'
  | 'token_delta'
  | 'run_completed'
  | 'run_failed'
  | 'run_cancelled'

export interface RunEvent {
  seq: number
  run_id: string
  event_type: EventType
  payload: Record<string, unknown>
  created_at: string
}

export interface ActivityDetail {
  label: string
  value: string
}

export type StepKind = 'routing' | 'probe' | 'llm' | 'tool' | 'action' | 'synthesis'
export type StepStatus = 'ok' | 'error' | 'skipped' | 'cancelled'

export interface SourceCandidate {
  source_id: string
  kind: 'dataset' | 'documents' | 'document' | 'web' | 'mcp'
  name: string
  selected: boolean
  reason: string
  score: number
}

export interface Citation {
  id: string
  kind: 'document' | 'dataset' | 'view' | 'decision'
  title: string
  source_uri: string | null
}

export type ViewKind =
  | 'chart'
  | 'table'
  | 'graph'
  | 'brief'
  | 'kpi_strip'
  | 'card_list'
  | 'ego_explorer'
  | 'anomaly_card'
  | 'comparison_matrix'

export type Tone = 'positive' | 'negative' | 'warning' | 'neutral'

export interface ViewSpec {
  id: string
  run_id: string
  kind: ViewKind
  title: string
  spec: Record<string, unknown>
  source_ids: string[]
  provenance?: ExecutionProvenance | null
  created_at: string
}

export interface DecisionOption {
  label: string
  pros: string[]
  cons: string[]
  estimated_impact: string | null
}

export type OutcomeStatus = 'pending' | 'confirmed' | 'partial' | 'wrong'

export interface DecisionOutcome {
  outcome_status: OutcomeStatus
  review_at?: string | null
  actual_outcome?: string | null
  lessons_learned?: string | null
}

export interface Decision extends DecisionOutcome {
  id: string
  run_id: string
  project_id: string
  title: string
  recommendation: string
  rationale: string
  confidence: 'low' | 'medium' | 'high'
  assumptions: string[]
  options: DecisionOption[]
  evidence_ids: string[]
  created_at: string
}

export interface DecisionDetail {
  decision: Decision
  evidence: Citation[]
  views: ViewSpec[]
}

export interface ApprovalRequest {
  id: string
  run_id: string
  action_plugin: string
  action_args: Record<string, unknown>
  reason: string
  status: 'pending' | 'approved' | 'rejected'
  note: string | null
  execution_status: 'not_started' | 'running' | 'succeeded' | 'failed' | 'uncertain'
  decided_at: string | null
  created_at: string
}

export interface WorkspaceStatus {
  settings: { web_search_enabled: boolean }
  web_search_configured: boolean
  web_search_provider: string
  web_search_effective: boolean
  llm_provider: string
  llm_model: string
  mcp_enabled: boolean
  deployment_mode?: 'hosted' | 'self_hosted'
  llm_configured?: boolean
}

export interface StarterPackSummary {
  pack_id: string
  name: string
  tagline: string
  description: string
  persona: string
  sample_files: string[]
  playbook_names: string[]
  slot_count: number
  suggested_prompts: string[]
}

export interface StarterPackLaunchResponse {
  project_id: string
  project_name: string
  pack_id: string
  report_id: string
  dataset_ids: string[]
  document_ids: string[]
  playbook_ids: string[]
  suggested_prompts: string[]
  elapsed_ms: number
}

export interface PluginInfo {
  name: string
  category: 'ingestor' | 'tool' | 'visualizer' | 'action' | 'transform'
  description: string
  requires_approval: boolean
  uses_web: boolean
  available: boolean
  unavailable_reason: string | null
  origin: 'builtin' | 'plugin_dir' | 'entry_point' | 'mcp'
  input_schemas: string[]
  input_schema: Record<string, unknown>
}

export type SemanticKind = 'metric' | 'glossary' | 'endorsed_query'

export interface SemanticEntry {
  id: string
  project_id: string
  kind: SemanticKind
  name: string
  description: string
  dataset_name: string | null
  sql_expression: string | null
  synonyms: string[]
  endorsed: boolean
  source_run_id: string | null
  created_at: string
  updated_at: string
}

export interface SemanticEntryInput {
  kind: SemanticKind
  name: string
  description: string
  dataset_name?: string | null
  sql_expression?: string | null
  synonyms?: string[]
  endorsed?: boolean
}

export interface KpiItem {
  label: string
  value: string
  raw_value: number | null
  delta_label: string | null
  status: Tone
  sparkline: number[]
  meaning: string | null
}

export interface KpiStripSpec {
  items: KpiItem[]
}

export interface CardListItem {
  id: string
  title: string
  subtitle: string | null
  status_label: string | null
  status_tone: Tone
  primary_fields: Record<string, string>
  detail_fields: Record<string, unknown>
  source_ids: string[]
}

export interface CardListSpec {
  items: CardListItem[]
  allow_table_toggle: boolean
}

export interface EgoNeighbor {
  entity_id: string
  name: string
  entity_type: string
  relation: string
  direction: 'outbound' | 'inbound'
  evidence_doc_ids: string[]
  confidence: number
}

export interface EgoExplorerSpec {
  focal_entity_id: string
  focal_name: string
  focal_type: string
  focal_summary: string | null
  neighbors: EgoNeighbor[]
}

export interface AnomalyCardSpec {
  headline: string
  explanation: string
  severity: 'info' | 'warning' | 'critical'
  metric_label: string | null
  observed_value: string | null
  expected_range: string | null
  sparkline: number[]
  suggested_prompt: string | null
}

export type MatrixValue = string | number | boolean | null

export interface ComparisonRow {
  label: string
  values: MatrixValue[]
  winner_idx: number | null
}

export interface ComparisonMatrixSpec {
  entities: string[]
  groups: { group: string; rows: ComparisonRow[] }[]
}

export interface StarterQuestion {
  label: string
  prompt: string
  intent_hint: 'analytics' | 'research' | 'hybrid' | 'decision'
}

export interface SourceDigest {
  id: string
  source_id: string
  source_kind: 'dataset' | 'document'
  headline: string
  bullets: string[]
  headline_view: ViewSpec | null
  starter_questions: StarterQuestion[]
  generated_by: 'deterministic' | 'llm'
  created_at: string
}

export interface StarterState {
  digests: SourceDigest[]
  starter_questions: StarterQuestion[]
}

export type UncertaintyFlag =
  | 'partial_coverage'
  | 'source_blocked'
  | 'stale_source'
  | 'low_confidence'
  | 'unverified_claim'

export interface CitedPassage {
  citation_index: number
  source_id: string
  source_title: string
  source_uri: string
  ingested_at: string
  excerpt: string
}

export interface ExecutionProvenance {
  sql_queries: string[]
  rows_analyzed: number | null
  total_rows: number | null
  sampled: boolean
  filters_applied: string[]
  passages: CitedPassage[]
  uncertainty_flags: UncertaintyFlag[]
  data_freshness: Record<string, string>
}

export type PipelineStage =
  | 'queued'
  | 'acquiring'
  | 'validating'
  | 'indexing'
  | 'ready'
  | 'degraded'
  | 'failed'

export interface QualityCheckResult {
  check_name: string
  passed: boolean
  severity: string
  affected_rows: number
  details: string
}

export interface PipelineRun {
  run_id: string
  project_id: string
  source_id: string
  idempotency_key: string
  stage: PipelineStage
  bronze_hash: string | null
  silver_snapshot_path: string | null
  rows_ingested: number
  rows_quarantined: number
  quality_checks: QualityCheckResult[]
  error_message: string | null
  started_at: string
  completed_at: string | null
}

export interface PipelineSyncResponse {
  pipeline_run_id: string
  job_id: string
  status: PipelineStage
  idempotent_replay: boolean
}

export interface DlqRecord {
  dlq_id: string
  pipeline_run_id: string
  source_id: string
  row_index: number | null
  raw_payload_json: string
  error_code: string
  error_detail: string
  replayed: boolean
  created_at: string
}

export interface DlqReplayEnqueueResponse {
  dlq_id: string
  job_id: string
  status: string
}

export interface DatasetPreview {
  dataset_id: string
  name: string
  columns: string[]
  rows: unknown[][]
  row_count: number
  total_rows: number
  truncated: boolean
}

export interface Watch {
  watch_id: string
  project_id: string
  name: string
  semantic_entry_id: string | null
  decision_id: string | null
  source_id: string | null
  cron_expr: string
  enabled: boolean
  last_run_at: string | null
  next_run_at: string | null
  last_status: string | null
  last_result: Record<string, unknown>
  created_at: string
  updated_at: string
}

export interface WatchCreate {
  name: string
  semantic_entry_id: string
  decision_id?: string | null
  source_id?: string | null
  cron_expr: string
  enabled?: boolean
}

export type Role = 'viewer' | 'analyst' | 'approver' | 'admin'

export interface AuthMe {
  user_id: string
  subject: string
  email: string | null
  role: Role
  groups: string[]
  auth_mode: string
  capabilities: string[]
}

export interface AuditEvent {
  event_id: string
  timestamp: string
  actor_id: string
  actor_role: string
  action: string
  target_type: string
  target_id: string | null
  project_id: string | null
  outcome: 'ok' | 'denied' | 'error'
  details: Record<string, unknown>
}

export interface BudgetStatus {
  project_id: string
  month: string
  tokens_used: number
  monthly_token_budget: number
  percent_used: number
  warn_at_percent: number
  warn: boolean
  exceeded: boolean
}

export interface UsageBucket {
  key: string
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  estimated_cost_usd: number
  event_count: number
}

export interface ProjectUsageBucket extends UsageBucket {
  monthly_token_budget: number
  percent_used: number
  warn: boolean
  exceeded: boolean
}

export interface UsageSummary {
  month: string
  total_prompt_tokens: number
  total_completion_tokens: number
  total_tokens: number
  total_estimated_cost_usd: number
  avg_run_latency_ms: number
  dlq_rate: number
  by_project: ProjectUsageBucket[]
  by_user: UsageBucket[]
  by_model: UsageBucket[]
  models: Record<string, string>
  default_project_monthly_tokens: number
}
