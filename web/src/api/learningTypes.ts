export type AdaptationStatus = 'active' | 'pending_approval' | 'rolled_back' | 'disabled'

export interface AdaptationRecord {
  id: string
  project_id: string
  scope: 'project' | 'global'
  kind: 'project_rename' | 'sql_pattern' | 'source_weight' | 'judgment_rule' | 'playbook_draft' | 'working_brief'
  summary: string
  target_id: string
  before_json: Record<string, unknown>
  after_json: Record<string, unknown>
  evidence_run_ids: string[]
  status: AdaptationStatus
  created_at: string
}

export interface SourceTelemetry {
  source_key: string
  entity_type: string
  total_calls: number
  success_calls: number
  blocked_calls: number
  cited_in_decisions: number
  avg_latency_ms: number
  reliability_score: number
  updated_at: string
}

export interface PlaybookStep {
  step_index: number
  plugin_name: string
  purpose: string
  param_template: Record<string, unknown>
}

export interface Playbook {
  id: string
  project_id: string
  name: string
  description: string
  trigger_pattern: string
  steps: PlaybookStep[]
  source_run_id: string | null
  status: 'draft' | 'active' | 'disabled'
  times_used: number
  created_at: string
}
